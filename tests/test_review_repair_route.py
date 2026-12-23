"""Independent findings are repaired by the original owner, never by the verifier."""
from types import SimpleNamespace

from forchat.primitives.retry_policy import repair_batches
from forchat.workflows.self_repair import _return_findings


def test_repairs_are_grouped_by_original_delivery_only():
    owner = {"app": 3}
    cases = {
        "render": {"status": "failed", "observation": "blank"},
        "select": {"status": "failed", "observation": "not selected"},
        "already": {"status": "passed", "observation": "ok"},
        "missing": {"status": "unverified", "observation": "not run"},
        "ambiguous": {"status": "failed", "observation": "incorrect"},
    }
    owners = {name: owner for name in cases}
    owners["ambiguous"] = {"app": 3, "other": 2}
    assert repair_batches(cases, owners) == {("app", 3): {"render": "blank", "select": "not selected"}}


def test_existing_reservation_prevents_duplicate_repairs(monkeypatch):
    from forchat.workflows import self_repair

    monkeypatch.setattr(self_repair, "case_owners", lambda rt, parent: {"goal":{"w": 1}})
    parent = SimpleNamespace(id="lead", template="lead")
    reviewer = SimpleNamespace(id="check", delivery=2)
    report = SimpleNamespace(case_results={"goal":{"status":"failed","observation":"empty"}})
    w = SimpleNamespace(parent_id="lead", status="done", delivery=1, report=object())
    calls = []
    def post(wid, text, **kwargs):
        calls.append((wid, kwargs))
        rt._followups[wid] = {"delivery":2}
        return True
    rt = SimpleNamespace(
        workers={"w":w}, wf=SimpleNamespace(workers={"lead":SimpleNamespace(tools=["send_worker"])}),
        providers=SimpleNamespace(tools=None, tool_pipeline=()), post_message=post,
        _root_id=parent.id, _followups={},
    )
    assert _return_findings(rt, parent, reviewer, report)
    assert not _return_findings(rt, parent, reviewer, report)
    assert calls == [("w", dict(sender="lead", after_delivery=1, acceptance_cases=["goal"]))]


def test_reviewer_failure_reopens_owner_then_requires_review_of_fixed_candidate(tmp_path):
    from test_requirement_coordinator import _run
    from test_requirement_driven import _report, _write_and_commit

    check = ("run_checks", {"check_scope":{"candidate_files":["app.txt"],
                                           "checks":[{"script":"verify.py","name":"export"}]}})
    passed = _report("export")
    broken = ("report", {"verdict":"FAIL", "summary":"Missing title", "unresolved":["Missing title"],
                         "case_results":{"export":{"status":"failed","observation":"No title on export"}}})
    rt, root = _run(tmp_path, {
        "n001-root":[
            [("dispatch", {"children":[{"task":"Implement export","acceptance_cases":["export"]}],"wait":True})],
            [check], [("dispatch", {"children":[{"template":"reviewer","task":"Review export"}],"wait":True})],
            [("wait", {"worker_ids":["n002-work"]})], [("run_checks", {})],
            [("send", {"worker_id":"n003-reviewer","after_delivery":1,"message":"Review fixed title and full output."})],
            [("wait", {"worker_ids":["n003-reviewer"]})], [passed]],
        "n002-work":[
            _write_and_commit("initial", {"app.txt":"no title",
                                         "verify.py":"from pathlib import Path\nassert Path('app.txt').is_file()\n"}),
            [check], [passed], _write_and_commit("repair", {"app.txt":"Title"}), [check], [passed]],
        "n003-reviewer":[[("run_checks", {})], [broken], [("run_checks", {})], [passed]],
    })
    try:
        assert root.status == "done" and root.report.verdict == "PASS"
        assert (rt.workspace.root/"app.txt").read_text() == "Title"
        assert len(rt.workers) == 3
        assert len(rt.log.query(type="worker_followup_requested",worker_id="n002-work")) == 1
        review = rt.log.query(type="report",worker_id="n003-reviewer")
        assert [r["report"]["verdict"] for r in review] == ["FAIL", "PASS"]
        assert root.check_receipt.candidates == rt.workers["n003-reviewer"].check_receipt.candidates
    finally:
        rt.log.close()
