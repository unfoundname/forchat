"""Evidence from the implementation tree and the integrated application have different jobs."""
import json
import shutil

import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import _collect, _report, _scope, _write_and_commit

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")


def test_fixture_owner_can_leave_real_readback_unverified_but_lead_cannot_sign(tmp_path):
    name = "export"
    observed = {name: {"status":"unverified","observation":"Real package produced after merge."}}
    checks = _scope(name, "reader.py")
    local = ("report", {"verdict":"PASS", "summary":"Reader tested on generated fixture.",
                        "case_results":observed, "integration_required":{name:"Read back the final package."}})
    rt, owner = _run(tmp_path, {
        "n001-root":[
            [("dispatch", {"acceptance_cases":[name],"wait":True, "children":[
                {"task":"Provide a reader for the final package.", "acceptance_cases":[name]}]})],
            [_collect("n002-work")], [("run_checks", {"check_scope":checks})],
            [("report", {"summary":"Real package not yet built.","verdict":"FAIL"})],
        ],
        "n002-work":[
            _write_and_commit(name, {"reader.py":"def read(v):return v[0]",
                                     "test_export.py":"from reader import read\nassert read(b'ab') == 97\n"}),
            [("run_checks", checks)], [local],
        ],
    })
    try:
        child = rt.workers["n002-work"]
        assert child.report.verdict == "PASS" and child.report.case_results == observed
        assert (rt.workspace.root/"reader.py").exists()
        assert owner.report.verdict == "FAIL" and not owner.checks_passed
        assert any(e.get("reason")=="integration_missing" for e in rt.log.query(type="checks_result"))
        assert not rt.log.query(type="worker_error")
    finally:
        rt.log.close()


def test_deferred_observation_never_overrides_a_failure_or_an_uncovered_goal():
    from forchat.primitives.types import WorkerInstance
    from forchat.workflows.report_cases import case_report_problem
    worker = WorkerInstance("owner","work","reader", dispatch_preflight={"acceptance_cases":[{"name":"export"}]})
    args = {"verdict":"PASS","case_results":{"export":{"status":"unverified","observation":"missing"}}}
    assert case_report_problem(worker, args)
    args["case_results"]["export"]["status"] = "failed"
    assert case_report_problem(worker, args, local_handoff={"export"})


def test_local_pass_hands_the_real_dependency_to_parent_without_waiting(tmp_path):
    from test_requirement_plan import _specs
    requirement = "read back a new record"
    local = _report("format")
    pending = {requirement: "Replace the sample store and read the saved record from a fresh client."}
    rt, root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"acceptance_cases": [requirement], "wait": True, "children": [
                {"task": "Format a record", "acceptance_cases": ["format"]}]})],
            [_collect("n002-work")],
            [("report", {"summary": "Stopped before integration", "verdict": "FAIL"})],
        ],
        "n002-work": [
            _write_and_commit("format", {"format.py": "def display(x): return str(x)",
                                          "test_format.py": "from format import display\nassert display(7)=='7'"}),
            [("run_checks", _scope("format", "format.py"))],
            [("report", {**local[1], "integration_required": pending})],
        ],
    })
    try:
        child = rt.workers["n002-work"]
        assert "integration_required" in _specs(rt, child)["report"]["properties"]
        assert "integration_required" not in _specs(rt, root)["report"]["properties"]
        assert child.report.verdict == "PASS", child.report.summary
        assert (rt.workspace.root / "format.py").is_file()
        assert not root.checks_passed
        reports = rt.log.query(type="report", worker_id=child.id)
        assert reports[-1]["report"]["integration_required"] == pending
        response = next(r["result"] for r in rt.log.iter_events("tools")
                        if r["type"] == "tool_result" and r.get("tool") == "wait_workers")
        assert "待联调" in response and requirement in response and pending[requirement] in response
    finally:
        rt.log.close()


def _paired_run(tmp_path, *, omit=""):
    # Neither implementation tree can import the other. The combined check runs only after merging.
    goals = ["encode", "decode"]
    suite = """import json, os
from enc import encode
from dec import decode
encoded = encode(37)
assert encoded == '25'
print('FORCHAT_INTEGRATION=' + json.dumps(dict(case='encode', entry='enc.encode(37)', observed=encoded)))
decoded = decode(encoded)
assert decoded == 37
if not OMIT:
    print('FORCHAT_INTEGRATION=' + json.dumps(dict(case='decode', entry='dec.decode(encoded)', observed=str(decoded))))
""".replace("OMIT", {"": "False", "root": "True", "review": "'n004-reviewer' in os.environ['FORCHAT_EVIDENCE_DIR']"}[omit])
    scope = {"checks": [{"name": "suite", "script": "combined.py", "covers": goals}],
             "candidate_files": ["enc.py", "dec.py"]}
    result = _report("encode")
    result[1]["case_results"].update(_report("decode")[1]["case_results"])
    main = [
        [("dispatch", {"acceptance_cases": goals, "wait": True, "children": [
            {"task": "Implement " + goal, "acceptance_cases": [goal]} for goal in goals]})],
        [_collect("n002-work", "n003-work")],
        [("run_checks", {"check_scope": scope})],
    ]
    scripts = {"n001-root": main,
               "n002-work": [_write_and_commit("encode", {
                   "enc.py": "def encode(n): return format(n, 'x')",
                   "test_encode.py": "from enc import encode\nassert encode(37)=='25'", "combined.py": suite}),
                   [("run_checks", _scope("encode", "enc.py"))], [_report("encode")]],
               "n003-work": [_write_and_commit("decode", {
                   "dec.py": "def decode(s): return int(s, 16)",
                   "test_decode.py": "from dec import decode\nassert decode('25')==37"}),
                   [("run_checks", _scope("decode", "dec.py"))], [_report("decode")]]}
    if omit != "root":
        main.append([("dispatch", {"children": [{"template": "reviewer", "task": "Check both directions"}],
                                  "wait": True})])
        review = result if not omit else ("report", {"summary": "Missing readback", "verdict": "FAIL"})
        scripts["n004-reviewer"] = [[("run_checks", {})], [review]]
    if omit:
        main.append([("report", {"verdict": "FAIL", "summary": "Missing readback"})])
    else:
        main.append([result])
    return _run(tmp_path, scripts)


def test_one_exit_code_cannot_prove_two_independent_goals(tmp_path):
    from forchat.run_report import render_run_report
    rt, root = _paired_run(tmp_path, omit="root")
    try:
        check, = rt.log.query(type="checks_result", worker_id=root.id)
        assert check["items"][0]["exit_code"] == 0
        assert not check["passed"] and root.check_receipt is None
        assert check["reason"] == "integration_missing" and check["failed_checks"] == ["decode"]
        assert "n003-work" in check["detail"] and "FORCHAT_INTEGRATION=" in check["detail"]
        assert rt.log.query(type="report_repair_requested", worker_id=root.id)
        call, = [e for e in rt.log.query(type="tool_result", worker_id=root.id) if e["tool"] == "run_checks"]
        assert (call["tool_execution"], call["action_result"]) == ("ok", "check_failed")
        assert "缺联调结果 1" in render_run_report(rt.log.root)
    finally:
        rt.log.close()


def test_combined_suite_runs_once_each_for_coordinator_and_reviewer(tmp_path):
    from test_requirement_plan import _specs
    rt, root = _paired_run(tmp_path)
    try:
        assert root.report.verdict == "PASS", root.report.summary
        reviewer = rt.workers["n004-reviewer"]
        assert "integration_required" not in _specs(rt, reviewer)["report"]["properties"]
        for worker in [root.id, "n004-reviewer"]:
            check, = rt.log.query(type="checks_result", worker_id=worker)
            item, = check["items"]
            assert item["integration"]["decode"] == {"entry": "dec.decode(encoded)", "observed": "37"}
            assert item["integration"]["encode"]["observed"] == "25"
    finally:
        rt.log.close()


def test_reviewer_cannot_borrow_the_coordinators_observation(tmp_path):
    rt, root = _paired_run(tmp_path, omit="review")
    try:
        assert root.checks_passed is True
        review, = rt.log.query(type="checks_result", worker_id="n004-reviewer")
        assert not review["passed"] and review["failed_checks"] == ["decode"]
        assert root.report.verdict != "PASS"
    finally:
        rt.log.close()


def test_parent_must_not_relabel_an_independent_finding_as_an_external_blocker(tmp_path):
    from test_requirement_plan import _workflow

    from forchat.primitives import Runtime, WorkerInstance
    from forchat.primitives.types import Report
    from forchat.providers import FakeProvider
    from forchat.tool_bridge import build
    rt = Runtime(_workflow(), FakeProvider([]), tmp_path / "run", external_tools=build())
    try:
        goal = {"acceptance_cases": [{"name": "readback"}]}
        root = WorkerInstance("n001-root", "root", "Export and reload", status="running", dispatch_preflight=goal)
        owner = WorkerInstance("n002-work", "work", "Export", root.id, status="done", delivery=2)
        leaf = WorkerInstance("n003-work", "work", "Read", owner.id, status="done", dispatch_preflight=goal)
        reviewer = WorkerInstance("n004-reviewer", "reviewer", "Check", root.id, status="done")
        finding = "New records are missing after restart"
        reviewer.report = Report(reviewer.id, "done", finding, verdict="FAIL",
                                 case_results={"readback": {"status": "failed", "observation": finding}})
        rt.workers = {w.id:w for w in (root, owner, leaf, reviewer)}
        rt._root_id = root.id
        payload = {"verdict":"FAIL","summary":finding,"unresolved":[finding],
                   "blocker":{"reason":"Cannot proceed", "resume_when":"Wait", "evidence_quote":finding}}
        for tool, result in [("wait", finding), ("inspect", finding), ("run_checks", "验收总结果：PASS\n" + finding)]:
            rt.log.append("tool_result", worker_id=root.id, tool=tool, result=result, delivery=1,
                          tool_execution="ok", action_result="passed")
            rt._tool_report(root, rt.wf.workers["root"], payload)
            assert root.report is None and root.pending_repair
        assert not rt.log.query(type="report_repair_blocked")
        rt._tool_report(root, rt.wf.workers["root"], {**payload, "blocker":None})
        advice = rt.log.query(type="report_repair_requested")[-1]["reason"]
        assert finding in advice and "n002-work after_delivery=2" in advice and "n003-work" not in advice
        assert "n004-reviewer after_delivery=1" in advice
    finally:
        rt.log.close()


def test_fixture_gap_survives_followup_then_releases_the_same_candidate_for_review(tmp_path):
    from forchat.primitives import Runtime
    from forchat.providers import FakeProvider
    from forchat.tool_bridge import build
    from forchat.workflows.integration import stale_integration_notice
    from forchat.workflows.runtime_updates import pending_context
    first = "from store import save\nfake = {}\nsave(fake, 'blue')\nassert fake['theme']=='blue'\n"
    integrated = """import json, shelve, tempfile
from store import save
from pathlib import Path
with tempfile.TemporaryDirectory() as d:
    path = str(Path(d) / 'values')
    with shelve.open(path) as writer:
        assert 'theme' not in writer
        save(writer, 'blue')
    with shelve.open(path, 'r') as reader:
        value = reader['theme']
        assert value == 'blue'
        print('FORCHAT_INTEGRATION=' + json.dumps(dict(case='persist', entry='save then reopen', observed=value)))
"""
    missing = {"persist": "Only a dictionary was tested. Reopen the saved file."}
    local = _report("format")
    scope = _scope("persist", "store.py")
    rt, root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"acceptance_cases": ["persist"], "wait": True, "children": [
                {"task": "Write record", "acceptance_cases": ["format"]}]})],
            [_collect("n002-work")],
            [("run_checks", {"check_scope": scope})],
            [("report", {"verdict":"FAIL", "summary":"Fixture only"})],
            [("send", {"worker_id":"n002-work", "after_delivery":1, "message":"Exercise real storage."})],
            [("wait", {"worker_ids":["n002-work"]})],
            [("run_checks", {})],
            [("dispatch", {"children":[{"template":"reviewer", "task":"Check readback"}], "wait":True})],
            [_report("persist")],
        ],
        "n002-work": [
            _write_and_commit("write", {"store.py": "def save(store, val): store['theme'] = val",
                                        "test_persist.py": first}),
            [("run_checks", scope)],
            [("report", {**local[1], "integration_required":missing})],
            _write_and_commit("verify", {"test_persist.py": integrated}),
            [("run_checks", scope)], [local],
        ],
        "n003-reviewer": [[("run_checks", {})], [_report("persist")]],
    })
    try:
        assert len(rt.workers) == 3 and root.report.verdict == "PASS", root.report.summary
        child = rt.workers["n002-work"]
        assert child.delivery == 2 and child.report.integration_required == missing
        assert missing["persist"] in pending_context(rt, root)
        before, after = rt.log.query(type="checks_result", worker_id=root.id)
        assert before["failed_checks"] == ["persist"] and not before["passed"]
        assert after["passed"] and after["items"][0]["integration"]["persist"]["observed"] == "blue"
        review, = rt.log.query(type="checks_result", worker_id="n003-reviewer")
        assert review["receipt"]["baseline"] == after["receipt"]["baseline"]
        assert review["receipt"]["candidate_files"] == after["receipt"]["candidate_files"]
        assert len(rt.log.query(type="report_repair_requested")) == 1
    finally:
        rt.log.close()
    restored = Runtime(rt.wf, FakeProvider([]), tmp_path / "events", workspace=rt.workspace,
                       external_tools=build(), worktree_factory=rt.worktree_factory)
    try:
        assert restored.workers[child.id].report.integration_required == missing
        for wid in [root.id, "n003-reviewer"]:
            actor = restored.workers[wid]
            assert actor.check_receipt.observed_cases == {"persist"}
            assert not stale_integration_notice(restored, actor)
        assert missing["persist"] in pending_context(restored, restored.workers[root.id])
    finally:
        restored.log.close()


def test_jointly_owned_targets_do_not_create_extra_integration_work():
    from types import SimpleNamespace

    from test_requirement_plan import _workflow

    from forchat.primitives import WorkerInstance
    from forchat.primitives.types import Report
    from forchat.workflows.integration import (
        case_owners,
        integration_targets,
        stale_integration_notice,
    )
    goals = ["archive", "manifest"]
    assigned = {"acceptance_cases":[{"name": name} for name in goals]}
    root = WorkerInstance("r", "root", "release", dispatch_preflight=assigned)
    owners = [WorkerInstance(name, "work", name, root.id, dispatch_preflight=assigned)
              for name in ("write", "test")]
    rt = SimpleNamespace(wf=_workflow(), workers={w.id:w for w in [root, *owners]})
    checks = [{"name":"release", "script":"release.py", "covers":goals}]
    assert not integration_targets(rt, root, checks)
    audit = WorkerInstance("audit", "work", "Verify", root.id, dispatch_preflight={
        "acceptance_cases":[{"name":"archive"}], "recheck_of":{"worker_id":"write", "delivery":1}})
    rt.workers[audit.id] = audit
    assert "audit" not in case_owners(rt, root)["archive"]
    assert not integration_targets(rt, root, checks)
    root.check_scope = {"checks":checks}
    root.check_receipt = SimpleNamespace(current=lambda: True)
    assert not stale_integration_notice(rt, root)
    owners[0].report = Report("write", "done", "Only checked the fixture", verdict="PASS",
                              integration_required={"archive":"Open the generated archive"})
    assert "archive" in stale_integration_notice(rt, root)


def test_failed_integration_assertion_must_be_repaired_without_changing_the_target(tmp_path):
    from test_requirement_plan import _workflow

    from forchat.primitives import Runtime, WorkerInstance
    from forchat.providers import FakeProvider
    from forchat.tool_bridge import build
    from forchat.workflows.runtime_updates import pending_context
    rt = Runtime(_workflow(), FakeProvider([]), tmp_path / "run", external_tools=build())
    try:
        goals = {"acceptance_cases":[{"name":"reload"}]}
        root = WorkerInstance("n001-root", "root", "Save", status="running", dispatch_preflight=goals,
                              checks_passed=False, check_scope=_scope("reload","values.py"))
        owner = WorkerInstance("n002-work", "work", "Write", root.id, status="done", dispatch_preflight=goals)
        rt._root_id = root.id
        rt.workers = {w.id:w for w in [root, owner]}
        rt.log.append("checks_result", worker_id=root.id, delivery=1, passed=False, reason="check_failed",
                      detail="reload: FAIL(exit=1)", failed_checks=["reload"])
        rt._tool_report(root, rt.wf.workers["root"], {"verdict":"FAIL", "summary":"Readback failed"})
        assert root.report is None and root.pending_repair
        pending = pending_context(rt, root)
        assert "reload" in pending and "n002-work" in pending
        rt.log.append("command_environment_blocked", worker_id=root.id, delivery=1, tool="run_checks",
                      reason="missing_dependency", detail="Interpreter is unavailable on this host")
        rt._tool_report(root, rt.wf.workers["root"], {
            "verdict": "FAIL", "summary": "Unable to retry", "unresolved": ["reload"],
            "blocker": {"reason":"No interpreter", "resume_when":"Install runtime",
                        "evidence_quote":"Interpreter is unavailable on this host"},
        })
        assert root.report and root.report.verdict == "FAIL"
    finally:
        rt.log.close()


def test_ambiguous_or_unrelated_output_is_never_evidence():
    from forchat.check_evidence import integration_observations
    prefix = "FORCHAT_INTEGRATION="
    actual = {"case":"load","entry":"read()","observed":"37"}
    good = prefix + json.dumps(actual)
    row = {"status":"pass","returncode":0,"stdout":"# " + good}
    assert integration_observations(row, ["load"])["load"]["observed"] == "37"
    assert not integration_observations(row, ["save"])
    assert not integration_observations({**row, "returncode":1}, ["load"])
    assert not integration_observations({**row, "stdout":"", "stderr":good}, ["load"])
    for text in ("not JSON", "null", '{"case":"load","case":"load","entry":"read","observed":"37"}',
                 json.dumps({**actual, "observed":" "}), json.dumps({**actual, "fixture":True}),
                 json.dumps({**actual, "entry":None})):
        assert not integration_observations({**row, "stdout":prefix+text}, ["load"])
    different = prefix + json.dumps({**actual, "observed":"46"})
    assert not integration_observations({**row, "stdout":"\n".join((good,different,good))}, ["load"])


def test_structured_observation_survives_but_conflicting_or_empty_details_do_not():
    from forchat.check_evidence import integration_observations
    from forchat.secrets_runtime import secret_scope

    def read(*values):
        lines = ["# FORCHAT_INTEGRATION=" + json.dumps({"case":"load","entry":"read","observed":v})
                 for v in values]
        row = {"status":"pass","returncode":0,"stdout":"\n".join(lines)}
        return integration_observations(row, ["load"])

    result = {"receivers":[{"seconds":0.5,"width":640}],"speechWords":14,"text":"private-body"}
    with secret_scope({"EXAMPLE":"private-body"}):
        value = read(result, dict(reversed(list(result.items()))))["load"]
        assert "private-body" not in value["observed"]
        assert json.loads(value["observed"])["receivers"][0]["width"] == 640
    for invalid in ({}, [], {"a":[]}, [None, "  "], {"a":float("nan")}):
        assert not read(invalid)
    assert not read({"x":"x"*720+"a"}, {"x":"x"*720+"b"})
    assert not read("x"*720+"a","x"*720+"b")
    assert len(read({"x":"a"*720})["load"]["observed"]) <= 600


def test_late_fixture_disclosure_cannot_reuse_a_broad_pass_on_unchanged_files(tmp_path):
    scope = _scope("save", "store.py")
    saved = _report("save")
    rt, root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children":[{"task":"Save", "acceptance_cases":["save"]}], "wait":True})],
            [("wait", {"worker_ids":["n002-work"], "until":"all"})],
            [("run_checks", {"check_scope":scope})],
            [("send", {"worker_id":"n002-work", "after_delivery":1, "message":"Confirm what was checked."})],
            [("wait", {"worker_ids":["n002-work"], "until":"all"})],
            [("dispatch", {"children":[{"template":"reviewer","task":"Inspect the result"}], "wait":True})],
            [("report", {"verdict":"FAIL","summary":"Need readback"})],
        ],
        "n002-work": [
            _write_and_commit("save", {"store.py":"def save(store): store['name']='x'",
                                       "test_save.py":"from store import save\nstore={}\nsave(store)\nassert store['name']=='x'"}),
            [("run_checks",scope)], [saved],
            [("run_checks",scope)],
            [("report", {**saved[1], "integration_required":{"save":"Verify on disk"}})],
        ],
    })
    try:
        assert rt.log.query(type="checks_result", worker_id=root.id)[0]["passed"]
        assert rt.workers["n002-work"].report.integration_required
        assert not any(w.template == "reviewer" for w in rt.workers.values())
        assert root.report.verdict != "PASS"
        rejection, = rt.log.query(type="spawn_rejected", worker_id=root.id)
        assert rejection["reason"] == "integration_missing" and "save" in rejection["detail"]
    finally:
        rt.log.close()
