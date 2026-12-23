"""Report gate: workers configured with min_children cannot finish alone."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import MINIMAL, run, tmpdir

from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.workflows.report_guard import fanout_nudge, min_children_problem, min_writes_problem


class _Log:
    def __init__(self) -> None:
        self.events = []

    def append(self, kind, **fields) -> None:
        self.events.append((kind, fields))


def test_min_children_gate() -> None:
    worker = SimpleNamespace(id="lead")
    tpl = SimpleNamespace(min_children=2)
    log = _Log()
    runtime = SimpleNamespace(
        workers={
            "lead": worker,
            "c1": SimpleNamespace(parent_id="lead"),
            "c2": SimpleNamespace(parent_id="lead"),
        },
        log=log,
    )
    assert min_children_problem(runtime, worker, tpl) == ""

    runtime.workers.pop("c2")
    problem = min_children_problem(runtime, worker, tpl)
    assert "至少派生 2 个" in problem and "当前只有 1 个" in problem
    assert log.events[0][0] == "report_rejected"


def test_fanout_nudge() -> None:
    worker = SimpleNamespace(id="lead")
    tpl = SimpleNamespace(min_children=2)
    log = _Log()
    runtime = SimpleNamespace(
        workers={"lead": worker, "c1": SimpleNamespace(parent_id="lead")},
        log=log,
    )
    nudge = fanout_nudge(runtime, worker, tpl, 3)
    assert "spawn_batch" in nudge and "至少派生 2 个" in nudge
    assert fanout_nudge(runtime, worker, tpl, 4) == ""
    assert log.events[0][0] == "fanout_nudge"


def test_file_write_before_first_assignment_refreshes_advice_without_blocking():
    worker = SimpleNamespace(id="lead", write_count=0)
    tpl = SimpleNamespace(min_children=1, coordination_only=True)
    rt = SimpleNamespace(workers={"lead":worker}, log=_Log(), _dispatched_parents=set())
    assert "dispatch" in fanout_nudge(rt, worker, tpl, 3)
    worker.write_count += 1
    assert "接管" in fanout_nudge(rt, worker, tpl, 4)
    assert not fanout_nudge(rt, worker, tpl, 5)
    rt._dispatched_parents.add(worker.id)
    worker.write_count += 1
    assert not fanout_nudge(rt, worker, tpl, 6)


def test_min_writes_gate() -> None:
    worker = SimpleNamespace(id="lead", write_count=0)
    tpl = SimpleNamespace(min_writes=2)
    runtime = SimpleNamespace(log=_Log())
    problem = min_writes_problem(runtime, worker, tpl)
    assert "至少写入 2 个文件" in problem and "当前只有 0 个" in problem
    worker.write_count = 2
    assert min_writes_problem(runtime, worker, tpl) == ""


def _check_after_tool(name: str, *, changed: bool = True, hygiene_only: bool = False) -> None:
    folder = tmpdir()
    target = folder / ("frame.png" if name == "page_screenshot" else "source.txt")
    target.write_text("before", encoding="utf-8")
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    tools = ["run_checks", "repo_hygiene", name, "report"]
    raw["workers"]["root"].update(
        tools=tools, hooks={}, max_rounds=10,
        require_checks=not hygiene_only, require_hygiene=True,
    )
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent, known_tools=set(tools))
    checked = []

    def check(_):
        checked.append(target.read_text(encoding="utf-8"))
        return "验收总结果：PASS"

    def effect(_):
        if changed:
            target.write_text("after", encoding="utf-8")
        return {"write_file": "已写入 source.txt" if changed else "错误：写入失败",
                "edit_file": "已编辑 source.txt", "bash": "exit=1（写入后检查失败）",
                "page_screenshot": f"网页已截取 fixture @@IMAGE:{target}@@" if changed else "错误：页面 HTTP 503",
                "git": "已完成 checkout", "read": "before"}[name]

    callers = {"run_checks": check, "repo_hygiene": lambda _: "HYGIENE PASS", name: effect}
    external = {tool: ({"type": "function", "function": {"name": tool, "parameters": {}}}, caller)
                for tool, caller in callers.items()}
    report = ("report", {"summary": "当前版本交付", "verdict": "PASS"})
    effect_args = {"output": "frame.png"} if name == "page_screenshot" else {}
    sequence = [("run_checks", {}), ("repo_hygiene", {}), (name, effect_args), report]
    invalidated = changed or name in ("bash", "git")
    if invalidated:
        sequence.extend([("run_checks", {}), ("repo_hygiene", {}), report])
    provider = FakeProvider([tool_chunks([call]) for call in sequence])
    runtime = Runtime(workflow, provider, folder / "run", external_tools=external)
    root = runtime.start("检查之后的修改也必须重新验收")
    assert root.status == "done"
    assert provider.calls == len(sequence)
    assert checked == (["before", "after"] if invalidated else ["before"])
    assert root.write_count == int(changed and name in ("write_file", "edit_file"))
    events = runtime.log.read()
    rejected = [e for e in events if e["type"] == "report_rejected"]
    if invalidated:
        assert rejected[-1]["reason"] == ("hygiene" if hygiene_only else "checks")
        assert any(e["type"] == "checks_invalidated" and e["tool"] == name for e in events)
    else:
        assert not rejected


def test_mutations_invalidate_previous_checks() -> None:
    for name in ("write_file", "edit_file", "bash", "git", "page_screenshot"):
        _check_after_tool(name)


def test_mutations_invalidate_previous_hygiene() -> None:
    _check_after_tool("edit_file", hygiene_only=True)


def test_read_and_failed_write_preserve_checks() -> None:
    _check_after_tool("read", changed=False)
    _check_after_tool("write_file", changed=False)
    _check_after_tool("page_screenshot", changed=False)


def _check_after_sibling_write(shared: bool | None, *, worktrees: bool = False,
                             same_tree: bool = False, hygiene_only: bool = False) -> None:
    from forchat.isolation import workspace as current_workspace
    from forchat.isolation import workspace_scope
    from forchat.primitives.workspace import RunWorkspace
    from forchat.tools.write_file import write_file

    folder = tmpdir()
    workspace = None if shared is None else RunWorkspace.at(folder / "workspace")
    root_dir = folder if workspace is None else (
        workspace.root if shared else workspace.worker_dir("n001-root")
    )
    factory = None
    if worktrees:
        root_dir = folder / "trees" / ("shared" if same_tree else "n001-root")

        def factory(wid):
            path = root_dir if same_tree else folder / "trees" / wid
            path.mkdir(parents=True, exist_ok=True)
            return SimpleNamespace(path=path)

    root_dir.mkdir(parents=True, exist_ok=True)
    (root_dir / "source.txt").write_text("before", encoding="utf-8")
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["limits"]["shared_workspace"] = bool(shared)
    raw["workers"]["root"].update(
        tools=["run_checks", "repo_hygiene", "spawn", "report"], hooks={}, max_rounds=10,
        can_spawn=["coder"], require_checks=not hygiene_only, require_hygiene=True,
    )
    raw["workers"]["coder"].update(
        tools=["write_file", "report"], can_spawn=[], hooks={}, max_rounds=3,
        require_checks=False, require_hygiene=False,
    )
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent,
                                     known_tools={"run_checks", "repo_hygiene", "write_file"})
    checked = []

    def check(_):
        checked.append((current_workspace() / "source.txt").read_text(encoding="utf-8"))
        return "验收总结果：PASS"

    callers = {"run_checks": check, "repo_hygiene": lambda _: "HYGIENE PASS",
               "write_file": lambda args: write_file(**json.loads(args))}
    external = {tool: ({"type": "function", "function": {"name": tool, "parameters": {}}}, caller)
                for tool, caller in callers.items()}
    report = ("report", {"summary": "当前版本交付", "verdict": "PASS"})
    sequence = [("run_checks", {}), ("repo_hygiene", {}),
                ("spawn", {"template": "coder", "task": "修改source.txt", "wait": True}), report]
    invalidated = (shared is not False and not worktrees) or same_tree
    if invalidated:
        sequence.extend([("run_checks", {}), ("repo_hygiene", {}), report])
    responder = TemplateResponder({
        "root": [tool_chunks([call]) for call in sequence],
        "coder": [tool_chunks([("write_file", {"path": "source.txt", "content": "after"})]),
                  tool_chunks([("report", {"summary": "文本已改", "verdict": "PASS"})])],
    })
    runtime = Runtime(workflow, FakeProvider(responder), folder / "run", external_tools=external,
                      workspace=workspace, worktree_factory=factory)
    with workspace_scope(folder):
        root = runtime.start("A检查通过，B修改后A必须重新检查")
    assert root.status == "done"
    assert len(runtime.workers) == 2
    writer = next(item for item in runtime.workers.values() if item.id != root.id)
    assert writer.status == "done" and writer.write_count == 1
    assert (Path(writer.workspace_path or folder) / "source.txt").read_text(encoding="utf-8") == "after"
    assert checked == (["before", "after"] if invalidated else ["before"])
    rejected = [e for e in runtime.log.read() if e["type"] == "report_rejected"]
    assert bool(rejected) is invalidated
    if invalidated:
        assert rejected[0]["worker_id"] == root.id
        assert rejected[0]["reason"] == ("hygiene" if hygiene_only else "checks")


def test_sibling_write_invalidates_shared_workspace_checks() -> None:
    _check_after_sibling_write(True)
    _check_after_sibling_write(None)
    _check_after_sibling_write(True, hygiene_only=True)
    _check_after_sibling_write(False, worktrees=True, same_tree=True)


def test_sibling_write_preserves_isolated_workspace_checks() -> None:
    _check_after_sibling_write(False)
    _check_after_sibling_write(None, worktrees=True)


def main() -> int:
    return run("report gate 自检", [
        ("min_children", test_min_children_gate),
        ("fanout nudge", test_fanout_nudge),
        ("min_writes", test_min_writes_gate),
        ("修改后重验", test_mutations_invalidate_previous_checks),
        ("修改后重验卫生", test_mutations_invalidate_previous_hygiene),
        ("读取与拒绝写不失效", test_read_and_failed_write_preserve_checks),
        ("共享工作区兄弟修改后重验", test_sibling_write_invalidates_shared_workspace_checks),
        ("独立工作区不相互失效", test_sibling_write_preserves_isolated_workspace_checks),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
