"""per-worker plan/notes 自检：隔离、revision、注入、父 worker 只读。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import MINIMAL, run, tmpdir

from forchat.primitives import Runtime, WorkflowDef
from forchat.primitives.types import WorkerInstance
from forchat.providers import FakeProvider


def _setup():
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    for name in ("root", "coder"):
        raw["workers"][name]["tools"] = [
            "write_plan", "read_plan", "read_worker_plan", "write_note",
            "read_state", "report",
        ]
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent)
    runtime = Runtime(workflow, FakeProvider([]), tmpdir())
    root = WorkerInstance(id="root-1", template="root", task="t", status="running")
    child = WorkerInstance(id="n002-coder", template="coder", task="t",
                           parent_id="root-1", status="running")
    runtime.workers = {root.id: root, child.id: child}
    return runtime, root, child, workflow


def test_plan_is_per_worker_and_revisioned() -> None:
    runtime, root, child, workflow = _setup()
    tpl = workflow.workers["root"]
    assert "已保存" in runtime._tool_write_plan(
        root, tpl, {"goal": "root 的计划", "steps": ["r1"]})
    assert "已保存" in runtime._tool_write_plan(
        child, tpl, {"goal": "子任务计划", "steps": ["c1"]})

    assert runtime.load_plan("root-1")["goal"] == "root 的计划"
    assert runtime.load_plan("n002-coder")["goal"] == "子任务计划"

    stale = runtime._tool_write_plan(root, tpl, {
        "steps": ["r2"], "expected_revision": 99})
    assert "已被改到" in stale, stale

    ok = runtime._tool_write_plan(root, tpl, {
        "steps": ["r2"], "expected_revision": 1})
    assert "v2" in ok, ok
    assert runtime.load_plan("root-1")["revision"] == 2
    history = runtime.load_plan_history("root-1")
    assert [item["revision"] for item in history] == [1, 2]
    text = runtime._tool_read_plan_history(root, tpl, {})
    assert "v1" in text and "v2" in text, text


def test_plan_injected_only_into_own_prompt() -> None:
    runtime, root, child, workflow = _setup()
    tpl_root = workflow.workers["root"]
    tpl_coder = workflow.workers["coder"]
    runtime._tool_write_plan(root, tpl_root, {"goal": "root-only", "steps": ["a"]})
    runtime._tool_write_plan(child, tpl_coder, {"goal": "child-only", "steps": ["b"]})

    root_system = runtime._initial_messages(root, tpl_root)[0]["content"]
    child_system = runtime._initial_messages(child, tpl_coder)[0]["content"]
    assert "root-only" in root_system and "child-only" not in root_system
    assert "child-only" in child_system and "root-only" not in child_system


def test_notes_isolated_and_parent_can_read_plan() -> None:
    runtime, root, child, workflow = _setup()
    tpl = workflow.workers["root"]
    runtime._tool_write_note(root, tpl, {"key": "secret", "value": "root-note"})
    runtime._tool_write_note(child, tpl, {"key": "mine", "value": "child-note"})

    child_state = runtime._tool_read_state(child, tpl, {})
    assert "child-note" in child_state and "root-note" not in child_state
    assert runtime._tool_read_state(child, tpl, {"key": "secret"}) == "null"

    runtime._tool_write_plan(child, workflow.workers["coder"], {"goal": "子任务计划", "steps": ["核验候选"]})
    plan = runtime._tool_read_worker_plan(root, tpl, {"worker_id": "n002-coder"})
    assert "子任务计划" in plan
    assert runtime._tool_read_worker_plan(root, tpl, {"worker_id": "n002"}) == plan
    history = runtime._tool_read_plan_history(root, tpl, {"worker_id": "n002-coder"})
    assert "子任务计划" in history
    assert runtime._tool_read_plan_history(root, tpl, {"worker_id": "n002"}) == history
    assert "完整 worker_id" in runtime._tool_read_worker_plan(root, tpl, {"worker_id": "n002-other"})


def test_plan_validation_and_history_rotation() -> None:
    runtime, root, _child, workflow = _setup()
    tpl = workflow.workers["root"]
    bad = runtime._tool_write_plan(root, tpl, {
        "steps": [{"text": "x", "status": "bogus"}]})
    assert "不合法" in bad, bad

    import os
    old = os.environ.get("FORCHAT_PLAN_HISTORY_MAX")
    os.environ["FORCHAT_PLAN_HISTORY_MAX"] = "2"
    try:
        for index in range(3):
            ok = runtime._tool_write_plan(root, tpl, {
                "steps": [{"text": f"s{index}", "status": "todo"}],
                "expected_revision": index,
            })
            assert "已保存" in ok, ok
    finally:
        if old is None:
            os.environ.pop("FORCHAT_PLAN_HISTORY_MAX", None)
        else:
            os.environ["FORCHAT_PLAN_HISTORY_MAX"] = old
    history = runtime.load_plan_history("root-1")
    assert [item["revision"] for item in history] == [2, 3]


def main() -> int:
    return run("per-worker plan 自检", [
        ("plan 隔离与 revision", test_plan_is_per_worker_and_revisioned),
        ("plan 只注入自己", test_plan_injected_only_into_own_prompt),
        ("notes 隔离与父读 plan", test_notes_isolated_and_parent_can_read_plan),
        ("plan 校验与历史轮转", test_plan_validation_and_history_rotation),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
