"""Configuration must provide a reachable completion path before any model call."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import run, tmpdir

from forchat.primitives import Runtime, RunWorkspace, WorkflowDef, WorkflowError
from forchat.providers.fake import FakeProvider, TemplateResponder, tool_chunks


def definition(**overrides) -> dict:
    return {
        "name": "completion", "entry": "root", "workers": {
            "root": {"role": "Complete the task and report.",
                     "tools": ["report"], **overrides},
            "child": {"role": "Complete the task and report.", "tools": ["report"]},
        },
    }


def rejected(raw: dict, message: str) -> None:
    try:
        WorkflowDef.from_dict(raw, tmpdir(), known_tools={"run_checks", "repo_hygiene",
                                                       "write_file", "edit_file"})
    except WorkflowError as exc:
        assert message in str(exc), str(exc)
    else:
        raise AssertionError("unreachable completion gate was accepted")


def test_unreachable_completion_gates() -> None:
    rejected(definition(require_checks=True), "run_checks")
    rejected(definition(require_hygiene=True), "repo_hygiene")
    rejected(definition(min_writes=1), "write_file")
    rejected(definition(min_children=1), "spawn")
    rejected(definition(min_children=1, tools=["spawn", "report"]), "can_spawn")


def test_reachable_completion_and_start_hook() -> None:
    raw = definition(tools=["report", "run_checks", "repo_hygiene", "write_file", "spawn"],
                     require_checks=True, require_hygiene=True, min_writes=1,
                     min_children=1, can_spawn=["child"])
    known = {"run_checks", "repo_hygiene", "write_file"}
    assert WorkflowDef.from_dict(raw, tmpdir(), known_tools=known).entry == "root"
    raw = definition(min_children=1, hooks={"on_start": [{"spawn": "child"}]})
    assert WorkflowDef.from_dict(raw, tmpdir()).workers["root"].min_children == 1


def test_hard_budget_survives_serialization() -> None:
    raw = definition(budget={"tokens": 100, "hard_tokens": 200, "wall_seconds": 30})
    original = WorkflowDef.from_dict(raw, tmpdir())
    restored = WorkflowDef.from_dict(original.to_dict(), original.base_dir)
    assert restored.workers["root"].budget.hard_tokens == 200


def test_worker_name_lists_are_validated() -> None:
    for field in ("tools", "skills", "can_spawn", "scope"):
        rejected(definition(**{field: [1]}), field)


def test_spawn_rejects_invalid_task_values() -> None:
    raw = definition(tools=["spawn", "report"], can_spawn=["child"])
    workflow = WorkflowDef.from_dict(raw, tmpdir())
    turns = [tool_chunks([("spawn", {"template": "child", "task": task})])
             for task in (None, "  ", {"instruction": "not a task string"})]
    turns.append(tool_chunks([("report", {"verdict": "PASS", "summary": "invalid inputs rejected"})]))
    runtime = Runtime(workflow, FakeProvider(lambda _: turns.pop(0)), tmpdir())
    worker = runtime.start("Check invalid spawn inputs")
    assert worker.status == "done"
    assert len(runtime.workers) == 1
    assert len(runtime.log.query(type="spawn_rejected")) == 3


def test_scope_grants_use_actual_workspace() -> None:
    raw = definition(tools=["spawn", "report"], can_spawn=["child"])
    raw["limits"] = {"shared_workspace": True}
    workflow = WorkflowDef.from_dict(raw, tmpdir())
    provider = FakeProvider(TemplateResponder({
        "root": [
            tool_chunks([("spawn", {"template": "child", "task": "outside", "wait": True,
                                    "paths": [str(Path.cwd() / "outside-evaluation-workspace")]})]),
            tool_chunks([("spawn", {"template": "child", "task": "inside", "wait": True,
                                    "paths": ["project/slice"]})]),
            tool_chunks([("report", {"verdict": "PASS", "summary": "scope checked"})]),
        ],
        "child": [tool_chunks([("report", {"verdict": "PASS", "summary": "child completed"})])],
    }))
    runtime = Runtime(workflow, provider, tmpdir(), workspace=RunWorkspace.at(tmpdir()))
    assert runtime.start("Check workspace-relative authorization").status == "done"
    assert len(runtime.workers) == 2
    assert runtime.log.query(type="spawn_rejected")[0]["reason"] == "scope_grant"
    assert list(runtime.workers.values())[1].scope == ["project/slice"]


def main() -> int:
    return run("Completion configuration", [
        ("unreachable gates", test_unreachable_completion_gates),
        ("reachable gates", test_reachable_completion_and_start_hook),
        ("serialized hard budget", test_hard_budget_survives_serialization),
        ("worker name lists", test_worker_name_lists_are_validated),
        ("spawn task input", test_spawn_rejects_invalid_task_values),
        ("workspace-relative scope", test_scope_grants_use_actual_workspace),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
