"""worker 模板库自检：复用、覆盖、tools/skills 追加、错误提示。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.workflows.definition import WorkflowDef, WorkflowError


def _catalog():
    root = tmpdir() / "workers"
    folder = root / "reviewer"
    folder.mkdir(parents=True)
    (folder / "role.md").write_text("你是复用 reviewer。\n", encoding="utf-8")
    (folder / "worker.json").write_text(json.dumps({
        "role_file": "role.md",
        "can_spawn": [],
        "tools": ["read", "grep", "report"],
        "skills": ["base-skill"],
        "budget": {"tokens": 100, "wall_seconds": 60},
    }, ensure_ascii=False), encoding="utf-8")
    return load_worker_catalog(root)


def _workflow(reviewer: dict) -> dict:
    return {
        "name": "catalog-test",
        "version": 1,
        "entry": "root",
        "limits": {},
        "workers": {
            "root": {"role": "root", "can_spawn": ["reviewer"], "tools": ["spawn", "report"]},
            "reviewer": reviewer,
        },
    }


def test_catalog_loads_templates() -> None:
    catalog = _catalog()
    assert catalog.names() == ["reviewer"]
    entry = catalog.get("reviewer") or {}
    assert entry["role"].startswith("你是复用 reviewer")
    assert entry["skills"] == ["base-skill"]


def test_use_merges_tools_skills_and_budget() -> None:
    workflow = WorkflowDef.from_dict(
        _workflow({
            "use": "reviewer",
            "tools": ["extra"],
            "skills": ["code-review"],
            "budget": {"tokens": 10, "wall_seconds": 5},
        }),
        base_dir=tmpdir(),
        known_tools={"spawn", "report", "read", "grep", "extra"},
        known_skills={"base-skill", "code-review"},
        worker_catalog=_catalog(),
    )
    reviewer = workflow.workers["reviewer"]
    assert reviewer.role.startswith("你是复用 reviewer")
    assert reviewer.tools == ["read", "grep", "report", "extra"]
    assert reviewer.skills == ["base-skill", "code-review"]
    assert reviewer.budget.tokens == 10


def test_use_unknown_template_is_rejected() -> None:
    try:
        WorkflowDef.from_dict(
            _workflow({"use": "nope"}),
            base_dir=tmpdir(),
            worker_catalog=_catalog(),
        )
    except WorkflowError as exc:
        assert "不存在的 worker 模板" in str(exc)
    else:
        raise AssertionError("未知模板必须报错")


def test_shared_tools_resolve_before_skill_validation_and_survive_snapshots() -> None:
    raw = _workflow({"use": "reviewer", "tools": ["lookup"]})
    raw["shared_tools"] = ["lookup", "lookup"]
    raw["workers"]["root"]["skills"] = ["base-skill"]
    raw["parts"] = {"inspect": {"name": "Inspect", "entry": "reviewer"}}
    available = {"read", "grep", "lookup"}
    kwargs = dict(base_dir=tmpdir(), known_tools=available, known_skills={"base-skill": ("lookup",)})
    workflow = WorkflowDef.from_dict(raw, worker_catalog=_catalog(), **kwargs)
    assert workflow.shared_tools == ("lookup",)
    assert workflow.workers["root"].tools == ["spawn", "report", "lookup"]
    assert workflow.workers["reviewer"].tools == ["read", "grep", "report", "lookup"]
    for original in (workflow, workflow.select_part("inspect")):
        frozen = original.to_dict()
        restored = WorkflowDef.from_dict(frozen, **kwargs)
        assert restored.to_dict() == frozen
        assert restored.shared_tools == ("lookup",)
    raw.pop("shared_tools")
    raw["workers"]["root"].pop("skills")
    legacy = WorkflowDef.from_dict(raw, worker_catalog=_catalog(), **kwargs)
    assert not legacy.shared_tools and "shared_tools" not in legacy.to_dict()
    assert "lookup" not in legacy.workers["root"].tools


def test_invalid_shared_tools_are_rejected() -> None:
    for invalid in (None, "report", ["not_registered"], [""]):
        raw = _workflow({"role": "review", "tools": ["report"]})
        raw["shared_tools"] = invalid
        try:
            WorkflowDef.from_dict(raw, base_dir=tmpdir())
        except WorkflowError as exc:
            assert "shared_tools" in str(exc)
        else:
            raise AssertionError(f"未拒绝非法共享工具：{invalid!r}")


def test_use_without_catalog_is_rejected() -> None:
    try:
        WorkflowDef.from_dict(_workflow({"use": "reviewer"}), base_dir=tmpdir())
    except WorkflowError as exc:
        assert "workers/" in str(exc) or "模板库" in str(exc)
    else:
        raise AssertionError("没有模板库时 use 必须报错")


def test_spawn_catalog_and_enum() -> None:
    from forchat.primitives import Runtime
    from forchat.primitives.types import WorkerInstance
    from forchat.providers import FakeProvider

    raw = _workflow({"use": "reviewer"})
    raw["workers"]["reviewer"]["description"] = "独立审查 diff 和测试"
    raw["shared_tools"] = ["grep"]
    workflow = WorkflowDef.from_dict(
        raw, base_dir=tmpdir(),
        known_tools={"spawn", "report", "read", "grep"},
        worker_catalog=_catalog(),
    )
    runtime = Runtime(workflow, FakeProvider([]), tmpdir())
    root = WorkerInstance(id="root-1", template="root", task="t", status="running")
    tpl = workflow.workers["root"]
    system = runtime._initial_messages(root, tpl)[0]["content"]
    assert "可派生的 worker" in system and "独立审查 diff" in system, system
    catalog = system.split("--- 可派生的 worker", 1)[1].split("选择时想清楚", 1)[0]
    assert catalog.count("grep") == 1 and "read" in catalog
    spawn = next(spec for spec in runtime._tool_specs(tpl)
                 if spec["function"]["name"] == "dispatch")
    child = spawn["function"]["parameters"]["properties"]["children"]["items"]
    assert child["properties"]["template"]["enum"] == ["reviewer"]


def test_shared_prompt_prefix_precedes_template_and_instance_inputs() -> None:
    from os.path import commonprefix

    from forchat.primitives import Runtime
    from forchat.primitives.types import WorkerInstance
    from forchat.primitives.worker_prompt_contract import WORKER_CONTRACT
    from forchat.providers import FakeProvider

    raw = _workflow({"role": "different role", "tools": ["report"], "description": "Reviewer duties"})
    raw["workers"]["root"]["skills"] = ["shared-skill"]
    workflow = WorkflowDef.from_dict(raw, base_dir=tmpdir(), known_skills={"shared-skill"})
    runtime = Runtime(workflow, FakeProvider([]), tmpdir(), skill_loader=lambda _: "Stable skill body")
    try:
        def system(worker_id: str, template: str, task: str) -> str:
            worker = WorkerInstance(id=worker_id, template=template, task=task)
            return runtime._initial_messages(worker, workflow.workers[template])[0]["content"]

        first = system("first", "root", "task A")
        second = system("second", "root", "task B")
        reviewer = system("third", "reviewer", "task C")
        assert WORKER_CONTRACT in commonprefix([first, reviewer])
        shared = commonprefix([first, second])
        assert "Reviewer duties" in shared and "Stable skill body" in shared
        assert "你的 worker id 是 first，模板 root，" in first and "task A" in first
        assert "你的 worker id 是 second，模板 root，" in second and "task A" not in second
    finally:
        runtime.scheduler.shutdown()


def main() -> int:
    return run("worker 模板库自检", [
        ("加载模板", test_catalog_loads_templates),
        ("use 合并覆盖", test_use_merges_tools_skills_and_budget),
        ("工作流共享工具随分支和快照冻结", test_shared_tools_resolve_before_skill_validation_and_survive_snapshots),
        ("无效共享工具报错", test_invalid_shared_tools_are_rejected),
        ("未知模板报错", test_use_unknown_template_is_rejected),
        ("无模板库报错", test_use_without_catalog_is_rejected),
        ("spawn 目录与 enum", test_spawn_catalog_and_enum),
        ("模板与实例共享提示前缀", test_shared_prompt_prefix_precedes_template_and_instance_inputs),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
