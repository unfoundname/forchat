"""An empty project may start from an interface, without delegating routine setup."""
import json
import re
from copy import deepcopy
from dataclasses import replace

import pytest
from test_requirement_driven import _collect, _report, _responder, _scope, _write_and_commit
from test_shared_task_board import _close, _invoke, _publisher, _runtime

from forchat.isolation import LocalDevelopment, isolation_scope, workspace_scope
from forchat.providers import FakeProvider, tool_chunks
from forchat.workflows.report_guard import fanout_nudge


@pytest.fixture
def lead(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.isolation = LocalDevelopment()
    owner = _publisher(runtime)
    try:
        with workspace_scope(runtime.workspace.root), isolation_scope(runtime.isolation):
            yield runtime, owner, runtime.wf.workers[owner.template]
    finally:
        _close(runtime)


def test_empty_project_provides_a_dispatch_starting_point_without_probing(lead):
    rt, owner, template = lead
    root = rt.workspace.root
    folder = root / "forchat-input" / "task-work"
    folder.mkdir(parents=True)
    for name in ["brief.json", "conversation.json"]:
        (folder / name).write_text("{}", encoding="utf8")
    rt.worktree_factory = replace(rt.worktree_factory, handoff_files=tuple(
        (p.relative_to(root).as_posix(), "a" * 64) for p in folder.iterdir()
    ))
    system = rt._initial_messages(owner, template)[0]["content"]
    assert "启动时没有项目代码" in system
    assert "dispatch.shared" in system and "纯类型" in system
    assert "先 read 确认技术栈" not in system and "不要先写共享源码" not in system
    assert not rt.log.query(type="tool_call")
    tools = {s["function"]["name"]:s["function"] for s in owner.published_tools}
    assert {"dispatch", "write", "edit", "bash", "read", "report"} <= tools.keys()
    for name in ["write", "edit"]:
        assert "契约" in tools[name]["description"] and "产品逻辑" in tools[name]["description"]
    assert "就绪" in tools["dispatch"]["description"]


def test_seed_or_unread_attachment_never_receives_empty_start_guidance(lead):
    rt, owner, template = lead
    root = rt.workspace.root
    original = rt.worktree_factory
    (root / "forchat-input").mkdir()
    for name in ["reference.png", "attachments/brief.json"]:
        rt.worktree_factory = replace(original, handoff_files=((f"forchat-input/task-work/{name}", "a"*64),))
        assert "启动时没有项目代码" not in rt._initial_messages(owner, template)[0]["content"]
    (root / "forchat-input").rmdir()
    rt.worktree_factory = original
    (root / "app.py").write_text("print(1)", encoding="utf8")
    assert "启动时没有项目代码" not in rt._initial_messages(owner, template)[0]["content"]


def test_preparation_is_allowed_and_prompts_change_only_at_meaningful_milestones(lead):
    rt, owner, template = lead
    rt._initial_messages(owner, template)
    header = deepcopy(owner.published_tools)
    assert "错误" not in _invoke(rt, owner, "write", path="src/interfaces.ts",
                              content="export interface Item { value: string }")
    note = fanout_nudge(rt, owner, template, 2)
    assert "契约" in note and "dispatch" in note
    assert "错误" not in _invoke(rt, owner, "write", path="tsconfig.json", content="{}")
    assert not fanout_nudge(rt, owner, template, 3)
    result = _invoke(rt, owner, "contract", action="write", key="items",
                     content="Item value is text", status="frozen")
    assert "错误" not in result, result
    note = fanout_nudge(rt, owner, template, 4)
    assert "冻结" in note and "dispatch" in note
    assert "后台命令" in fanout_nudge(rt, owner, template, 5, background=True)
    assert not fanout_nudge(rt, owner, template, 6, background=True)
    assert not fanout_nudge(rt, owner, template, 7)
    assert (rt.workspace.root / "tsconfig.json").is_file()
    assert "exit=0" in _invoke(rt, owner, "bash", command=["git", "status", "--short"])
    assert rt._request_tools(template, owner) == header
    assert not rt.log.query(type="tool_denied")
    rt._dispatched_parents.add(owner.id)
    assert not fanout_nudge(rt, owner, template, 8)


def test_child_keeps_implementation_authority(lead):
    rt, owner, _ = lead
    child = rt._create_worker("work", "Deliver", owner, 1)
    template = rt.wf.workers["work"]
    rt._initial_messages(child, template)
    assert not fanout_nudge(rt, child, template, 1)
    assert "产品逻辑" not in json.dumps(
        [s for s in child.published_tools if s["function"]["name"] in ("write", "edit")], ensure_ascii=False)


def test_first_batch_uses_the_contract_while_background_setup_is_outstanding(tmp_path):
    # This small fixture is deterministic. The foreground cannot make progress
    # by waiting for setup: setup itself needs both consumers to have started.
    names = ["count", "sum"]
    shared = "Shared input: contract.json contains the list [3,4]. Use the fixture locally."
    setup = ("from pathlib import Path\nimport time\n"
             "while not all(any(Path('.worktrees').glob('*/*/'+n+'.txt')) for n in ['count','sum']):\n"
             " time.sleep(0.05)\nprint('both outputs observed')")
    result = _report(names[0])
    result[1]["case_results"].update(_report(names[1])[1]["case_results"])
    checks = {"candidate_files":[name + ".txt" for name in names],
              "checks":[_scope(name, name + ".txt")["checks"][0] for name in names]}
    scripts = {
        "n001-root": [
            _write_and_commit("contract", {"contract.json":"[3,4]"}),
            [("bash", {"command":["python","-c",setup],"background":True,"timeout_seconds":60})],
            [("dispatch", {"mode":"develop","shared":shared,"pool":["work","work"],
                           "children":[{"dedupe_key":n, "task":n, "acceptance_cases":[n]} for n in names]})],
            [_collect("n002-work","n003-work")],
            [("run_checks", {"check_scope":checks})],
            [("dispatch", {"children":[{"template":"reviewer","task":"Verify both results"}],"wait":True})],
            [result],
        ],
        "n004-reviewer": [[("run_checks",{})],[result]],
    }
    for index, (name, op, value) in enumerate([("count","len",2), ("sum","sum",7)], 2):
        scripts[f"n{index:03}-work"] = [
            [("board", {"action":"claim", "choices":[name]})],
            _write_and_commit(name, {
                name+".txt":str(value),
                "test_"+name+".py":("import json\nfrom pathlib import Path\n"
                                   f"assert {op}(json.loads(Path('contract.json').read_text())) == "
                                   f"int(Path('{name}.txt').read_text())\n"),
            }),
            [("run_checks", {"check_scope":_scope(name,name+".txt")})], [_report(name)],
        ]
    scripted = _responder(scripts)
    headers, received = [], set()

    def respond(messages):
        system = messages[0]["content"]
        if "你的 worker id 是 n001-root" in system:
            headers.append(system)
            if len(headers) == 4:
                job = re.search(r"job-[a-f0-9]+", str(messages))
                if job:
                    return tool_chunks([("wait", {"job_ids":[job[0]]})])
        for wid in ("n002-work","n003-work"):
            if "你的 worker id 是 " + wid in system and shared in str(messages):
                received.add(wid)
        return scripted(messages)

    rt = _runtime(tmp_path)
    rt.provider = FakeProvider(respond)
    rt.isolation = LocalDevelopment()
    try:
        owner = rt.start("Compute the count and sum from the same input.")
        calls = rt.log.query(type="tool_result")
        background, = [r for r in calls if r.get("job_id") and r["tool"]=="bash"]
        assert background.get("exit_code") == 0, str(background)[:650]
        assert "both outputs observed" in background["result"]
        claims = rt.log.query(type="task_claimed")
        start, = rt.log.query(type="background_started")
        reminders = rt.log.query(type="fanout_nudge",worker_id=owner.id)
        assert [e["reason"] for e in reminders] == ["preparation", "setup_in_flight"]
        assert reminders[-1]["ts"] < rt.log.query(type="board_published")[0]["ts"]
        assert len(claims) == 2 and all(start["ts"] < c["ts"] < background["ts"] for c in claims)
        trees = {rt.workspace.root / rt.workers[c["worker_id"]].dispatch_preflight["slice_checkout"]
                 for c in claims}
        assert len(trees) == 2
        assert all((tree/".git").is_file() and (tree/"contract.json").read_text() == "[3,4]" for tree in trees)
        assert len(set(headers)) == 1 and received == {"n002-work","n003-work"}
        assert len(rt.log.query(type="board_published")) == 1
        assert not rt.log.query(type="worker_error")
        assert owner.report.verdict == rt.workers["n004-reviewer"].report.verdict == "PASS"
    finally:
        _close(rt)

