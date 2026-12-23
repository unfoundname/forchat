"""A parent's exact dispatch reference grants one already written text attachment."""
import json
import os
from hashlib import sha256

import pytest

from forchat.command_result import observe_command, record_command_observations
from forchat.isolation import workspace_scope
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider
from forchat.tool_bridge import build


@pytest.fixture
def lane(tmp_path):
    run = tmp_path / "run"
    project = tmp_path / "project"
    tree = project / ".worktrees/slice"
    tree.mkdir(parents=True)
    tools = build()
    definition = WorkflowDef.from_dict({
        "name": "artifact-readback",
        "entry": "lead",
        "limits": {"max_depth": 4},
        "workers": {
            "lead": {"role": "Lead", "tools": ["write_artifact", "read", "spawn", "report"],
                     "can_spawn": ["review"]},
            "review": {"role": "Review", "tools": ["read", "report"]},
        },
    }, base_dir=tmp_path, known_tools=set(tools))
    rt = Runtime(definition, FakeProvider([]), run, workspace=RunWorkspace.at(project),
                 external_tools=tools, guard=Policy(project).check)
    parent = rt._create_worker("lead", "Lead task", None, 0)
    try:
        yield rt, parent, project, tree
    finally:
        rt.log.close()


def invoke(rt, worker, tool, **args):
    call = {"name": tool, "arguments": json.dumps(args, ensure_ascii=False)}
    with workspace_scope(rt.workspace.root):
        return rt._execute_tool(worker, rt.wf.workers[worker.template], call, [])


def write(rt, parent, name, content):
    result = invoke(rt, parent, "write_artifact", name=name, content=content)
    assert result.startswith("附件已写入 ")
    return result.splitlines()[0].removeprefix("附件已写入 ")


def child(rt, parent, task):
    return rt._create_worker("review", task, parent, parent.depth + 1,
                             dispatch_preflight={"tool_directory": ".worktrees/slice"})


def test_real_read_uses_exact_parent_grant_and_preserves_pagination_and_policy(lane):
    rt, parent, _, tree = lane
    path = write(rt, parent, "review.md", "第一行\r\n第二行\n第三行\n")
    reviewer = child(rt, parent, "可参考的实现方证据（仅用于定位）："+path+"；请独验。")
    assert json.loads(invoke(rt, reviewer, "read", path=path, offset=2, limit=1, format="json")) == {
        "text": "第二行\n", "complete": False,
    }
    assert "   1 | 第一行" in invoke(rt, parent, "read", path=path)
    (tree / "source.txt").write_text("child workspace", encoding="utf-8")
    assert "child workspace" in invoke(rt, reviewer, "read", path="source.txt")
    assert "format 必须" in invoke(rt, reviewer, "read", path=path, format="broken")

    previous = rt.guard
    rt.guard = lambda name, raw, scope: ("只读工具已撤销" if name == "read" else previous(name, raw, scope))
    assert "只读工具已撤销" in invoke(rt, reviewer, "read", path=path)


def test_immutable_direct_grant_is_required_and_must_follow_author_write(lane):
    rt, parent, _, _ = lane
    path = write(rt, parent, "review.md", "private receipt")
    ungranted = child(rt, parent, "请独验。")
    ungranted.task = f"请读取 {path}"
    assert "无法补读" in invoke(rt, ungranted, "read", path=path)
    substring = child(rt, parent, f"请读取 {path}.backup")
    assert "无法补读" in invoke(rt, substring, "read", path=path)
    grant = child(rt, parent, f"请读取 `{path}`")
    descendant = child(rt, grant, f"请读取 `{path}`")
    assert "无法补读" in invoke(rt, descendant, "read", path=path)

    other_writer = rt._create_worker("lead", "Other worker", parent, 1)
    sibling_path = write(rt, other_writer, "review.md", "a sibling's receipt")
    sibling_reader = child(rt, parent, f"请读取 `{sibling_path}`")
    assert "无法补读" in invoke(rt, sibling_reader, "read", path=sibling_path)

    late_path = f"artifacts/{parent.id}-late.md"
    early_child = child(rt, parent, f"请读取 `{late_path}`")
    assert write(rt, parent, "late.md", "not published at dispatch") == late_path
    assert "无法补读" in invoke(rt, early_child, "read", path=late_path)


def test_exact_version_requires_own_grant_and_detects_tampering(lane):
    rt, parent, _, _ = lane
    old = write(rt, parent, "versioned.md", "original snapshot")
    old_reviewer = child(rt, parent, f"请读取 `{old}`")
    new = write(rt, parent, "versioned.md", "new snapshot")
    assert new.startswith("artifacts/versions/")
    new_reviewer = child(rt, parent, f"请读取 `{new}`")
    assert "original snapshot" in invoke(rt, old_reviewer, "read", path=old)
    assert "无法补读" in invoke(rt, old_reviewer, "read", path=new)
    assert "new snapshot" in invoke(rt, new_reviewer, "read", path=new)
    (rt.dir / old).write_text("replaced after the recorded write", encoding="utf-8")
    assert "无法补读" in invoke(rt, old_reviewer, "read", path=old)


def test_worker_reads_its_own_registered_command_transcript(lane):
    rt, parent, _, tree = lane
    author = child(rt, parent, "Run the diagnostic.")
    call = {"ts": 1796688850.827125, "tool_call_id": "run-node"}
    transcript = {"stderr": "诊断退出 7\n"}
    with observe_command(rt.log, author, call):
        record_command_observations([{"source": "command", "outer_exit": 7}], transcript)
    event, = rt.log.query(type="command_observations")
    journal = event["observations"][-1]
    path = journal["transcript"]
    receipt = invoke(rt, author, "read", path=path, format="json")
    assert json.loads(json.loads(receipt)["text"]) == transcript
    target = rt.dir / path
    assert journal["sha256"] == sha256(target.read_bytes()).hexdigest()
    assert event["tool_call_id"] == "run-node"
    assert not rt.log.query(type="worker_artifact_written")

    sibling = child(rt, parent, f"Read {path}.")
    requester = child(rt, author, f"Read {path}.")
    assert all("无法补读" in invoke(rt, worker, "read", path=path)
               for worker in (parent, sibling, requester))

    collision = tree / path
    collision.parent.mkdir()
    collision.write_text("unverified workspace copy", encoding="utf-8")
    target.write_text("replacement", encoding="utf-8")
    assert "无法补读" in invoke(rt, author, "read", path=path)


def test_legacy_command_transcript_without_digest_does_not_fall_back_to_workspace(lane):
    rt, parent, _, tree = lane
    author = child(rt, parent, "Read an older transcript.")
    path = rt.log.artifact(f"{author.id}-command-1-1796688850.827125.json", '{"stderr":"old"}')
    rt.log.append("command_observations", worker_id=author.id, delivery=1, tool_call_id="old-node",
                  call_ts=1796688850.827125, observations=[{"source": "journal", "transcript": path}])
    collision = tree / path
    collision.parent.mkdir()
    collision.write_text("unverified workspace copy", encoding="utf-8")
    assert "无法补读" in invoke(rt, author, "read", path=path)


def test_read_never_follows_external_run_or_linked_attachment(lane, tmp_path, monkeypatch):
    rt, parent, _, _ = lane
    path = write(rt, parent, "review.md", "known bytes")
    reviewer = child(rt, parent, f"请读取 `{path}`")
    external = tmp_path / "another-run" / path
    external.parent.mkdir(parents=True)
    external.write_bytes((rt.dir / path).read_bytes())
    assert "路径越界" in invoke(rt, reviewer, "read", path=str(external))
    target = rt.dir / path
    target.unlink()
    os.link(external, target)
    assert "无法补读" in invoke(rt, reviewer, "read", path=path)
    target.unlink()
    try:
        target.symlink_to(external)
    except OSError:
        # Even without symlink creation privileges, exercise the alias check.
        target.write_bytes(external.read_bytes())
        resolve = type(target).resolve
        monkeypatch.setattr(type(target), "resolve",
                            lambda p, *a, **kw: external if p == target else resolve(p, *a, **kw))
    assert "无法补读" in invoke(rt, reviewer, "read", path=path)
