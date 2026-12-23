"""Exercise explicit collection against disposable parent and nested Git checkouts."""
import json
import shutil
import sys
from concurrent.futures import Future

import pytest
from _support import git

from forchat.isolation import ProjectIsolation, isolation_scope, workspace_scope
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider
from forchat.tool_bridge import build
from forchat.workflows.slice_delivery import slice_binding
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository


def setup_project(tmp_path):
    if not shutil.which("git"):
        pytest.skip("Git required for worktrees")
    project = tmp_path / "project"
    project.mkdir()
    (project / "name.txt").write_text("initial", encoding="utf8")
    (project / ".gitignore").write_text("local.txt\n", encoding="utf8")
    initialize_snapshot_repository(project)
    factory = GitWorktreeFactory(project, project / ".worktrees" / "run")
    tools = build()
    role = {"role": "Deliver one requirement.", "tools": ["spawn", "bash", "wait_workers", "report"],
            "can_spawn": ["work"], "require_delegated_pass": True}
    workflow = WorkflowDef.from_dict({
        "name": "collect", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {"root": role, "work": dict(role, implementation_worktree=True)},
    }, base_dir=tmp_path, known_tools=set(tools))
    runtime = Runtime(workflow, FakeProvider([]), tmp_path / "run", workspace=RunWorkspace.at(project),
                      worktree_factory=factory, external_tools=tools, guard=Policy(project).check)
    root = runtime._create_worker("root", "Integrate.", None, 0)
    runtime._root_id = root.id
    runtime._bind_worker_workspace(root)
    root.status = "running"
    return runtime, root, project


def child_of(runtime, parent, name):
    origin = (parent.dispatch_preflight or {}).get("slice_checkout")
    project = runtime.workspace.root
    container = project / origin / ".worktrees" if origin else runtime.worktree_factory.target_root
    tree = container / name
    scope = [tree.relative_to(project).as_posix()]
    binding = slice_binding(runtime, runtime.wf.workers["work"], project, scope, {}, origin)
    child = runtime._create_worker("work", name, parent, parent.depth + 1, scope=scope, dispatch_preflight=binding)
    runtime._bind_worker_workspace(child)
    child.status = "running"
    return child, tree


def deliver(runtime, child, tree, name="name.txt", verdict="PASS"):
    (tree / name).write_text(child.task, encoding="utf8")
    git(tree, "add", "--", name)
    git(tree, "commit", "-qm", child.task)
    finish(runtime, child, verdict)
    return git(tree, "rev-parse", "HEAD")


def finish(runtime, child, verdict):
    result = runtime._tool_report(child, runtime.wf.workers["work"], {"verdict": verdict, "summary": child.task})
    assert result == "report 已记录", result
    runtime._finish(child, "stop", reported=True)


def wait(runtime, parent, **args):
    call = {"id": "collect", "name": "wait_workers", "arguments": json.dumps(args)}
    return runtime._execute_tool(parent, runtime.wf.workers[parent.template], call, [])


def exercise_explicit_merge(tmp_path):
    runtime, parent, project = setup_project(tmp_path)
    left, left_tree = child_of(runtime, parent, "left")
    right, right_tree = child_of(runtime, parent, "right")
    first = deliver(runtime, left, left_tree, "left.txt")
    second = deliver(runtime, right, right_tree, "right.txt")
    wait(runtime, parent, include_receipts=True)
    assert not (project / "left.txt").exists() and not (project / "right.txt").exists()
    parent.checks_passed = True
    result = wait(runtime, parent, merge=True, include_receipts=True)
    assert first in result and second in result and "未合并" not in result, result
    assert parent.checks_passed is None
    assert git(project, "rev-parse", "HEAD^1", "HEAD^2").splitlines() == [first, second]
    assert (project / "left.txt").read_text() == "left" and (project / "right.txt").read_text() == "right"
    parent.checks_passed = True
    assert wait(runtime, parent, merge=True).count("无需重复合并") == 2
    assert parent.checks_passed and len(runtime.log.query(type="slice_merged")) == 2


def test_first_ready_submission_can_merge_while_peer_is_still_running(tmp_path):
    runtime, parent, project = setup_project(tmp_path)
    ready, ready_tree = child_of(runtime, parent, "ready")
    peer, _ = child_of(runtime, parent, "pending")
    runtime._futures[peer.id] = Future()
    first = deliver(runtime, ready, ready_tree, "ready.txt")
    result = wait(runtime, parent, worker_ids=[peer.id, ready.id], until="any", merge=True, include_receipts=True)
    assert first in result and "未合并" not in result
    assert not runtime._futures[peer.id].done() and peer.status == "running"
    assert git(project, "rev-parse", "HEAD") == first
    assert [event["owner"] for event in runtime.log.query(type="slice_merged")] == [ready.id]


def test_nested_receipt_only_integrates_up_one_level(tmp_path):
    runtime, parent, project = setup_project(tmp_path)
    # A live repository may have no exclusion rule for the run's nested checkouts.
    (project / ".git/info/exclude").write_text("", encoding="utf8")
    lead, lead_tree = child_of(runtime, parent, "lead")
    leaf, tree = child_of(runtime, lead, "leaf")
    commit = deliver(runtime, leaf, tree)
    assert "直属" in wait(runtime, parent, merge=True, worker_ids=[leaf.id])
    assert commit in wait(runtime, lead, merge=True, worker_ids=[leaf.id])
    assert (lead_tree / "name.txt").read_text() == "leaf"
    assert (project / "name.txt").read_text() == "initial"
    finish(runtime, lead, "PASS")
    assert commit in wait(runtime, parent, merge=True)
    assert (project / "name.txt").read_text() == "leaf"


def test_conflicting_children_leave_parent_at_last_clean_revision(tmp_path):
    runtime, parent, project = setup_project(tmp_path)
    left, tree = child_of(runtime, parent, "left")
    right, other = child_of(runtime, parent, "right")
    first = deliver(runtime, left, tree)
    second = deliver(runtime, right, other)
    result = wait(runtime, parent, merge=True)
    assert "合并冲突" in result and f"{right.id}：未合并" in result and "name.txt" in result, result
    assert git(project, "rev-parse", "HEAD") == first
    assert not git(project, "status", "--porcelain") and not (project / ".git/MERGE_HEAD").exists()
    assert (project / "name.txt").read_text() == "left" and git(other, "rev-parse", "HEAD") == second


@pytest.mark.parametrize("cause", ["dirty", "dirty_source", "changed", "followup", "partial", "ignored", "protected", "stale"])
def test_invalid_or_unsafe_delivery_is_not_merged(tmp_path, cause):
    runtime, parent, project = setup_project(tmp_path)
    child, tree = child_of(runtime, parent, "update")
    original = git(project, "rev-parse", "HEAD")
    filename = {"ignored": "local.txt", "protected": ".env"}.get(cause, "name.txt")
    if cause == "ignored":
        (tree / filename).write_text("new", encoding="utf8")
        git(tree, "add", "-f", "--", filename)
        (project / filename).write_text("private", encoding="utf8")
    deliver(runtime, child, tree, filename, "FAIL" if cause == "partial" else "PASS")
    if cause == "dirty":
        (project / filename).write_text("private", encoding="utf8")
    elif cause == "dirty_source":
        (tree / filename).write_text("private", encoding="utf8")
    elif cause == "changed":
        git(tree, "commit", "--allow-empty", "-qm", "later")
    elif cause == "followup":
        runtime.log.append("worker_followup_requested", worker_id=child.id, delivery=2, message="repair")
    elif cause == "stale":
        child.delivery += 1
    message = wait(runtime, parent, merge=True)
    assert f"{child.id}：未合并" in message, message
    assert git(project, "rev-parse", "HEAD") == original and not runtime.log.query(type="slice_merged")
    if cause in ("dirty", "ignored"):
        assert (project / filename).read_text() == "private"
    if cause in ("dirty", "dirty_source"):
        label = "合并目标" if cause == "dirty" else "来源切片"
        assert label in message and filename in message, message


@pytest.mark.parametrize("incoming", ["name.txt", "bundle.zip"])
def test_repair_never_overwrites_a_modified_or_colliding_delivery_file(tmp_path, incoming):
    from hashlib import sha256

    runtime, parent, project = setup_project(tmp_path)
    try:
        factory = runtime.worktree_factory
        base = factory.revision(project)
        child, tree = child_of(runtime, parent, "repair")
        source = deliver(runtime, child, tree, incoming)
        package = project / "bundle.zip"
        retained = {"bundle.zip": sha256(b"built").hexdigest()}
        if incoming == package.name:
            package.write_bytes(b"built")
            problem = "覆盖"
        else:
            package.write_bytes(b"user changed")
            problem = "合并目标"
        original = package.read_bytes()
        with pytest.raises(ValueError, match=problem):
            factory.prepare_merge(project, base, source, base, retained=retained)
        assert package.read_bytes() == original and factory.revision(project) == base
    finally:
        runtime.log.close()


def test_merge_does_not_extend_tool_permissions_or_scope(tmp_path):
    runtime, parent, project = setup_project(tmp_path)
    child, tree = child_of(runtime, parent, "work")
    deliver(runtime, child, tree)
    template = runtime.wf.workers[parent.template]

    def parameters():
        specs = runtime._tool_specs(template, parent)
        return next(s["function"]["parameters"]["properties"] for s in specs if s["function"]["name"] == "wait")

    assert "merge" in parameters()
    parent.scope = ["src"]
    assert "merge" not in parameters() and "权限" in wait(runtime, parent, merge=True)
    parent.scope = []
    template.tools.remove("bash")
    assert "merge" not in parameters() and "权限" in wait(runtime, parent, merge=True)
    template.tools.append("bash")
    for isolation in (ProjectIsolation(process="none"), ProjectIsolation(filesystem="read_only")):
        runtime.isolation = isolation
        assert "merge" not in parameters() and "权限" in wait(runtime, parent, merge=True)
    runtime.isolation = None
    runtime.guard = lambda name, args, scope: "blocked" if name == "bash" else None
    assert "blocked" in wait(runtime, parent, merge=True)
    assert "布尔" in wait(runtime, parent, merge="true")
    assert "非空" in wait(runtime, parent, merge=True, worker_ids=[])
    assert (project / "name.txt").read_text() == "initial"


@pytest.mark.skipif(sys.platform != "win32", reason="Project isolation requires Windows")
def test_registered_merges_inherit_project_isolation(tmp_path):
    runtime, parent, project = setup_project(tmp_path)
    sources = []
    for name in ("first", "second"):
        child, tree = child_of(runtime, parent, name)
        sources.append(deliver(runtime, child, tree, name + ".txt"))
    runtime.isolation = ProjectIsolation(network="none")
    with workspace_scope(project), isolation_scope(runtime.isolation):
        message = wait(runtime, parent, merge=True)
    assert message.count("已合并") == 2, message
    assert git(project, "rev-parse", "HEAD^1", "HEAD^2").splitlines() == sources
