"""Coordination and independent review are separate workflow choices."""
import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import (
    FLOW,
    WORKFLOWS,
    _collect,
    _dispatch,
    _report,
    _scope,
    _write_and_commit,
)
from test_requirement_plan import _workflow

from forchat.tool_bridge import build
from forchat.workflows import WorkflowDef, WorkflowError


def test_coordination_does_not_manufacture_a_reviewer_when_workflow_does_not_ask(tmp_path):
    source = _workflow()
    raw = source.to_dict()
    raw["name"] = "local-assessment"
    owner = raw["workers"]["root"]
    owner["role"] = "Run the joined application and report."
    owner["can_spawn"].remove(owner.pop("required_review"))
    del raw["workers"]["reviewer"]
    wf = WorkflowDef.from_dict(raw, WORKFLOWS/FLOW, known_tools=set(build()))
    assert not wf.workers[wf.entry].required_review
    assert source.workers[source.entry].required_review == "reviewer"
    case = _scope("output","result.txt")
    check = "run_checks", {"check_scope": case}
    texts = []
    runtime, lead = _run(tmp_path, {
        "n001-root": [[("dispatch",{"children":[_dispatch("output")],"wait":True})],
                      [_collect("n002-work")], [check], [_report("output")]],
        "n002-work": [
            _write_and_commit("output", {"result.txt":"yes","test_output.py":"assert True"}),
            [check], [_report("output")],
        ],
    }, workflow=wf, before_turn=texts.append)
    try:
        assert lead.report.verdict == "PASS" and len(runtime.workers) == 2
        assert "由 reviewer 独验" not in texts[0] and "自动派正式独验" not in texts[0]
        assert not any(row.get("template")=="reviewer" for row in runtime.log.query(type="worker_created"))
        assert lead.check_receipt.current()
    finally:
        runtime.log.close()


def test_release_preflight_is_versioned_and_opt_in():
    raw = _workflow().to_dict()
    assert raw["workers"]["root"].pop("preflight_before_package") is True
    legacy = WorkflowDef.from_dict(raw, WORKFLOWS/FLOW, known_tools=set(build()))
    assert not legacy.workers[legacy.entry].preflight_before_package
    assert "preflight_before_package" not in legacy.to_dict()["workers"]["root"]
    raw["workers"]["root"]["preflight_before_package"] = "false"
    with pytest.raises(WorkflowError, match="preflight_before_package"):
        WorkflowDef.from_dict(raw, WORKFLOWS/FLOW, known_tools=set(build()))
