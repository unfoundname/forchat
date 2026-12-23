"""Declared parts use the same tools, dependencies and completion rules as full runs."""
from __future__ import annotations

import pytest

from forchat.primitives import Runtime, WorkflowDef, WorkflowError
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks


def _config():
    leaf = {"role": "Complete the task and report.", "tools": ["report"]}
    return {
        "name": "project", "version": 3, "entry": "lead",
        "limits": {"max_workers": 12, "max_total_hard_tokens": 100_000},
        "parts": {"preview": {"name": "预览", "entry": "preview_lead"}},
        "workers": {
            "lead": {**leaf, "can_spawn": ["builder", "probe"], "tools": ["spawn", "report"]},
            "builder": leaf,
            "preview_lead": {**leaf, "can_spawn": ["probe"], "tools": ["spawn", "report"],
                             "required_review": "probe"},
            "probe": {**leaf, "scope": ["result.txt"],
                      "hooks": {"on_start": [{"spawn": "fixture_setup", "wait": True}]}},
            "fixture_setup": leaf,
        },
    }


def test_workflow_part_freezes_reachable_templates_and_original_gates(tmp_path):
    definition = WorkflowDef.from_dict(_config(), tmp_path)
    assert WorkflowDef.from_dict(definition.to_dict(), tmp_path).parts == definition.parts
    projected = definition.select_part("preview")
    assert projected.name == definition.name
    assert projected.version == definition.version
    assert projected.limits == definition.limits
    assert projected.entry == "preview_lead"
    assert set(projected.workers) == {"preview_lead", "probe", "fixture_setup"}
    assert projected.workers["preview_lead"].required_review == "probe"
    assert projected.workers["probe"].scope == ["result.txt"]
    frozen = projected.to_dict()
    assert "parts" not in frozen
    assert WorkflowDef.from_dict(frozen, tmp_path).to_dict() == frozen
    assert definition.entry == "lead" and set(definition.workers) == set(_config()["workers"])
    with pytest.raises(WorkflowError, match="未知工作流分支"):
        projected.select_part("preview")


@pytest.mark.parametrize("parts", [None, [], {"../x": {"name": "x", "entry": "probe"}},
    {"x": {"name": "", "entry": "probe"}}, {"x": {"name": "x", "entry": []}},
    {"x": {"name": "x", "entry": "missing"}}, {"x": {"name": "x", "entry": "lead"}},
    {"x": {"name": "x", "entry": "preview_lead", "scope": []}},
])
def test_invalid_workflow_part_is_rejected_during_load(tmp_path, parts):
    raw = _config()
    raw["parts"] = parts
    with pytest.raises(WorkflowError, match="parts"):
        WorkflowDef.from_dict(raw, tmp_path)


def test_workflow_part_cannot_reach_full_entry_via_hook(tmp_path):
    raw = _config()
    raw["workers"]["fixture_setup"] = {"role": "Report.", "tools": ["report"],
                                        "hooks": {"on_done": [{"spawn": "lead"}]}}
    with pytest.raises(WorkflowError, match="不能调用完整工作流入口"):
        WorkflowDef.from_dict(raw, tmp_path)


def test_workflow_part_requires_report_and_rejects_handoff_only_entry(tmp_path):
    raw = _config()
    raw["parts"]["preview"]["entry"] = "fixture_setup"
    raw["workers"]["fixture_setup"] = {"role": "Report.", "tools": []}
    with pytest.raises(WorkflowError, match="必须授权 report"):
        WorkflowDef.from_dict(raw, tmp_path)
    raw["workers"]["fixture_setup"] = {"role": "Report.", "tools": ["report"],
                                       "require_check_receipt": True}
    with pytest.raises(WorkflowError, match="不能要求派发验收回执"):
        WorkflowDef.from_dict(raw, tmp_path)


def test_partial_runtime_rejects_other_branch_and_runs_hook(tmp_path):
    raw = _config()
    raw["workers"]["probe"] = {**raw["workers"]["probe"], "scope": []}
    part = WorkflowDef.from_dict(raw, tmp_path).select_part("preview")
    report = tool_chunks([("report", {"verdict": "PASS", "summary": "Finished."})])
    responder = TemplateResponder({
        "preview_lead": [
            tool_chunks([("spawn", {"template": "builder", "task": "Try to escape this part", "wait": True})]),
            tool_chunks([("spawn", {"template": "probe", "task": "Review this part", "wait": True})]),
            report,
        ],
        "probe": [report],
        "fixture_setup": [report],
    })
    runtime = Runtime(part, FakeProvider(responder), tmp_path / "run")
    try:
        result = runtime.start("Run only the declared part.")
        assert result.report.verdict == "PASS"
        assert set(worker.template for worker in runtime.workers.values()) == {"preview_lead", "probe", "fixture_setup"}
        rejected, = runtime.log.query(type="spawn_rejected")
        assert (rejected["reason"], rejected["template"]) == ("not_allowed", "builder")
    finally:
        runtime.log.close()
