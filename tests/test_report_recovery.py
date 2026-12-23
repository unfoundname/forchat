"""Interrupted evidence can be kept without letting a malformed report sign anything."""
import json
import shutil

import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import _report, _scope, _write_and_commit
from test_requirement_plan import _specs, _workflow

from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build
from forchat.workflows.delivery.delivery_commands import delivery_plan
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository


@pytest.mark.parametrize("corrected", [True, False])
def test_invalid_reference_gets_one_report_only_round(tmp_path, corrected):
    from test_report_output_handoff import report, run_case

    wrong = report(["delivery.txt", "request.txt"])
    overwrite = ("write_file", {"path": "delivery.txt", "content": "unexpected"})
    runtime, workspace = run_case(tmp_path, [
        [wrong, overwrite],
        [overwrite, report(["delivery.txt"]) if corrected else wrong],
    ])
    try:
        leaf = runtime.workers["n002-leaf"]
        assert leaf.report.verdict == ("PASS" if corrected else "FAIL")
        assert leaf.report.artifacts == ["delivery.txt"]
        assert (workspace / "delivery.txt").read_text(encoding="utf-8") == "correct"
        assert len(runtime.log.query(type="report_correction_round", worker_id=leaf.id)) == 1
        requests = runtime.log.query(type="round_start", worker_id=leaf.id)
        assert len(requests) == 2
        assert len({(r["system_sha256"], r["tools_sha256"]) for r in requests}) == 1
        rejects = runtime.log.query(type="report_rejected", worker_id=leaf.id)
        assert [row["reason"] for row in rejects] == ["artifact_reference"] * (1 if corrected else 2)
        if not corrected:
            assert "未声明的工作区产物 request.txt" in leaf.report.unresolved[0]
        assert '下列 artifacts 数组' in rejects[0]["error"]
        assert '["delivery.txt"]' in rejects[0]["error"]
    finally:
        runtime.log.close()


def test_identical_denied_reports_preserve_the_blocker_instead_of_spinning(tmp_path):
    from test_required_review import report, workflow
    provider = FakeProvider([report() for _ in range(8)])
    rt = Runtime(workflow(tmp_path), provider, tmp_path/"log")
    try:
        root = rt.start("Require a review")
        assert root.status == "failed" and root.report.verdict == "FAIL"
        assert provider.calls == 3
        assert rt.log.query(type="worker_done")[-1]["reason"] == "report_stalled"
        assert "派生" in root.report.summary
    finally:
        rt.log.close()


def test_new_work_between_reports_clears_the_repeat_counter(tmp_path):
    from test_required_review import report, spawn, workflow
    provider = FakeProvider([report(), report(), spawn("reviewer"), report(), report()])
    rt = Runtime(workflow(tmp_path), provider, tmp_path/"log")
    try:
        root = rt.start("Request the missing review")
        assert root.status == "done" and root.report.verdict == "PASS"
        assert provider.calls == 5
    finally:
        rt.log.close()


def test_stalled_pending_submission_keeps_the_unresolved_draft_without_signing(tmp_path):
    draft = {"verdict": "PASS", "summary": "Requested result", "unresolved": ["Missing input"]}
    provider = FakeProvider([tool_chunks([("report", draft)]) for _ in range(6)])
    runtime = Runtime(_workflow(), provider, tmp_path/"log", external_tools=build())
    try:
        root = runtime.start("Check an incomplete submission.")
        assert root.report.verdict == "FAIL" and root.report.summary == draft["summary"]
        assert "Missing input" in root.report.unresolved
        assert len(runtime.log.query(type="report_pending")) == provider.calls == 3
        assert not root.report.check_receipt and not root.report.delivery_commands
    finally:
        runtime.log.close()


@pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")
def test_nested_worker_returns_suggestions_without_granting_commands_to_the_coordinator(tmp_path):
    result = _report("export")
    operation = ["python", "package.py"]
    suggestion = {"command": operation, "outputs": ["dist/item.zip"]}
    check = ("run_checks", {"check_scope": _scope("export", "source.txt")})
    wrapped = {"arguments": json.dumps({**result[1], "unresolved": ["external device untested"],
                                        "delivery_commands": [suggestion], "evidence": ["local test"]})}
    rt, root = _run(tmp_path, {
        "n001-root": [[("dispatch", {"children": [{"task": "Export", "acceptance_cases": ["export"]}],
                                      "wait": True})],
                      [("report", {"verdict": "FAIL", "summary": "Read the handoff."})]],
        "n002-work": [[("dispatch", {"children": [{"task": "Export data", "acceptance_cases": ["export"]}]})],
                      [("wait", {})], [check], [result]],
        "n003-work": [_write_and_commit("export", {"source.txt": "data", "test_export.py": "assert True",
                                                     "package.py": "raise RuntimeError('never run')"}),
                      [check], [("report", wrapped)]],
    })
    try:
        child = rt.workers["n003-work"]
        assert child.report.verdict == "PASS"
        assert child.report.unresolved == ["external device untested"]
        assert child.report.evidence[0] == "local test"
        assert any("package.py" in line and "未授权" in line for line in child.report.evidence)
        assert not child.report.delivery_commands
        assert not delivery_plan(rt, root).commands
        assert "enum" not in _specs(rt, root)["bash"]["properties"]["command"]
        assert not rt.log.query(type="report_pending", worker_id=child.id)
        wait = next(r["result"] for r in rt.log.iter_events("tools")
                    if r.get("worker_id") == "n002-work" and r["type"] == "tool_result" and r["tool"] == "wait")
        assert "package.py" in wait and "external device untested" in wait
    finally:
        rt.log.close()


def _call(raw):
    message = tool_chunks([("report", {})])
    message[1]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = raw
    return message


@pytest.mark.parametrize("fault", ["bracket", "brace", "extra", "tail", "path_escape", "missing_comma"])
@pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")
def test_partial_json_is_only_a_draft_and_requires_a_fresh_verdict(tmp_path, fault):
    payload = {"summary": "checked", "verdict": "PASS", "case_results": {"result": {
        "status": "passed", "observation": "valid [brackets] and } inside text"}},
        "unresolved": ["still open"]}
    raw = json.dumps(payload)
    if fault == "bracket":
        raw = raw.replace('}}, "unresolved"', '}], "unresolved"')
    elif fault == "brace":
        raw = raw.replace('}}, "unresolved"', '}, "unresolved"')
    elif fault == "extra":
        raw = raw.replace('"result":', '{"result":')
    elif fault == "path_escape":
        payload["case_results"]["result"]["observation"] = r"See D:\Project"
        raw = json.dumps(payload).replace(r"D:\\Project", r"D:\Project")
    elif fault == "missing_comma":
        raw = raw.replace('}}, "unresolved"', '}} "unresolved"')
    else:
        raw = raw[:-1]
    with pytest.raises(ValueError):
        json.loads(raw)
    project = tmp_path / "project"
    project.mkdir()
    initialize_snapshot_repository(project, empty=True)
    request = {"children": [{"task": "Implement", "acceptance_cases": ["result"]}], "wait": True}
    recheck = {"arguments":"{}"} if fault == "tail" else {}
    runtime = Runtime(_workflow(), FakeProvider([
        tool_chunks([("dispatch", request)]),
        tool_chunks([("report", {"verdict": "FAIL", "summary": "Incomplete implementation"})]),
        _call(raw), tool_chunks([("report", recheck)]), tool_chunks([("report", {"verdict": "FAIL"})]),
        tool_chunks([("report", {"verdict": "FAIL", "summary": "not recovered"})])]),
        tmp_path / "run", workspace=RunWorkspace.at(project), external_tools=build(),
        guard=Policy(project).check,
        worktree_factory=GitWorktreeFactory(project, project / ".worktrees" / "r"))
    try:
        worker = runtime.start("Check report format")
        assert worker.report.verdict == "FAIL"
        assert worker.report.summary == "checked" and worker.report.unresolved == ["still open"]
        assert worker.report.case_results == payload["case_results"]
        pending = runtime.log.query(type="report_pending", worker_id=worker.id)
        assert len(pending) == 2 and all("verdict" in event["missing"] for event in pending)
        assert len(runtime.log.query(type="report", worker_id=worker.id)) == 1
        assert not runtime.log.query(type="tool_denied")
        assert not runtime.log.query(type="tool_error")
    finally:
        runtime.log.close()


@pytest.mark.parametrize("raw", [
    '{"summary":"incomplete', '{"summary":"ambiguous","verdict":"PASS","verdict":"FAIL"',
    '{"summary":"completed","verdict":"PASS","unknown":5',
    '{"summary":"no evidence","verdict":"PASS"} garbage',
])
def test_uncertain_or_duplicate_fields_never_sign_or_replace_an_existing_claim(tmp_path, raw):
    runtime = Runtime(_workflow(), FakeProvider([_call(raw), tool_chunks([("report", {
        "summary": "not signed", "verdict": "FAIL"})])]), tmp_path)
    try:
        root = runtime.start("Reject damaged input")
        assert root.report.verdict == "FAIL" and root.report.summary == "not signed"
        assert runtime.log.query(type="tool_error") and not runtime.log.query(type="report_pending")
    finally:
        runtime.log.close()


def test_one_spurious_open_brace_per_known_case_preserves_only_an_unsigned_draft():
    from forchat.primitives import WorkerInstance
    from forchat.workflows.report_input import recover_report_draft

    names = ["one", "two", "three", "four"]
    worker = WorkerInstance("n002-work", "work", "Check results", dispatch_preflight={
        "acceptance_cases": [{"name": name} for name in names]})
    cases = {k: {"status": "passed", "observation": "Result contains a literal }, { and a quote \""} for k in names}
    report = {"summary": "Completed checks", "verdict": "PASS", "case_results": cases}
    raw = json.dumps(report)
    for key in names[1:]:
        raw = raw.replace(f', "{key}":', f', {{"{key}":')
    def recover(text):
        with pytest.raises(json.JSONDecodeError) as error:
            json.loads(text)
        return recover_report_draft(worker, text, error.value)
    assert recover(raw) == {"summary": report["summary"], "case_results": cases}
    assert recover(raw.replace('"three":', '"two":')) is None
    assert recover(raw.replace('"two":', '"unknown":')) is None
    assert recover(raw[:-1]) is None
    assert not worker.report_draft and not worker.report
