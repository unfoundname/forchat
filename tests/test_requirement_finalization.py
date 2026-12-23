"""Reproduce failures at the boundary between handoff, integration, and approval."""
import shutil

import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import _report, _scope, _write_and_commit

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")


def test_corrected_case_name_repairs_a_saved_partial_report_without_masking_failures(tmp_path):
    name = "restore-after-restart"
    expected = _report(name)
    wrong = _report("restore-alias")
    older = _report("other-failed")
    older[1]["case_results"]["other-failed"]["status"] = "failed"
    check = _scope(name, "model.py")
    amended = ("report", {"case_results": expected[1]["case_results"]})
    dropin = {"task": "restore persisted content", "acceptance_cases": [name]}
    rt,root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children": [dropin], "wait": True})],
            [("run_checks", {"check_scope":check})],
            [("dispatch", {"children":[{"template":"reviewer","task":"Review"}],"wait":True})],
            [wrong], [amended],
        ],
        "n002-work": [
            _write_and_commit(name, {"model.py":"result = 1","test_"+name+".py":"assert True"}),
            [("run_checks",check)], [older], [amended], [expected],
        ],
        "n003-reviewer": [[("run_checks",{})],[expected]]
    })
    try:
        assert root.report.verdict == "PASS"
        assert set(root.report.case_results) == {name}
        assert any("restore-alias" in s for s in root.report.evidence)
        assert len(rt.log.query(type="report_pending", worker_id=root.id)) == 1
        pending = rt.log.query(type="report_pending", worker_id="n002-work")
        assert len(pending)==2 and "other-failed" in pending[-1]["missing"]
    finally:
        rt.log.close()


def test_review_requires_parent_receipt_and_cannot_approve_an_acknowledged_open_issue(tmp_path):
    name = "export"
    expected = _report(name)
    scope = _scope(name, "data.txt")
    review = ("dispatch", {"children": [{"template":"reviewer","task":"Review"}], "wait":True})
    def with_issue(role):
        return "report", {**expected[1], "unresolved": [role+" result not implemented"]}
    rt,root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children": [{"task":"prepare", "acceptance_cases":[name]}], "wait":True})],
            [review], [("run_checks", {"check_scope":scope})], [review],
            [with_issue("release")], [("report", {"verdict":"FAIL"})],
        ],
        "n002-work": [
            _write_and_commit(name, {"data.txt":"ready","test_export.py":"assert True"}),
            [("run_checks",scope)], [with_issue("external")],
        ],
        "n003-reviewer": [
            [("run_checks", {})], [with_issue("review")],
            [("report", {"unresolved":[], "evidence":["Confirmed implemented, external field test waived."]})],
        ],
    })
    try:
        rejection, = rt.log.query(type="spawn_rejected", worker_id=root.id)
        assert rejection["reason"]=="missing_parent_checks"
        assert "run_checks" in rejection["detail"] and "check_scope" in rejection["detail"]
        assert rt.workers["n002-work"].report.verdict=="PASS"
        assert rt.workers["n003-reviewer"].report.verdict=="PASS"
        assert root.report.verdict=="FAIL" and root.report.unresolved
        for w in ("n003-reviewer", root.id):
            pending, = rt.log.query(type="report_pending", worker_id=w)
            assert "unresolved" in pending["missing"] and "FAIL" in pending["missing"]
    finally:
        rt.log.close()


@pytest.mark.parametrize("reverse", [False,True])
def test_nested_subsets_of_build_outputs_require_one_build_and_all_files(tmp_path, reverse):
    command = ["python","build.py"]
    paths = ["main.js","render.js"]
    build = "from pathlib import Path\nfor p in ['main.js','render.js']: Path(p).write_text(p)\n"
    tasks = [{"task":s, "acceptance_cases":[s]} for s in ["load","view"]]
    scripts = {"n001-root": [
        [("dispatch", {"children":tasks, "wait":True})],
        [("bash", {"command":command})], [("report", {"verdict":"FAIL","summary":"probe"})]]}
    for i, task in enumerate(tasks):
        name = task["task"]
        outputs = paths if bool(i)==reverse else paths[1:]
        report = {**_report(name)[1], "delivery_commands":[{"command":command,"outputs":outputs}]}
        scripts[f"n00{i+2}-work"] = [
            _write_and_commit(name, {"build.py":build,"test_"+name+".py":"assert True"}),
            [("run_checks", _scope(name, "build.py"))], [("report", report)],
        ]
    rt,root = _run(tmp_path, scripts)
    try:
        receipts = [e["delivery_command"] for e in rt.log.query(type="tool_result",worker_id=root.id)
                    if e.get("passed") and e.get("delivery_command")]
        assert len(receipts)==1 and set(receipts[0]["outputs"])==set(paths)
    finally:
        rt.log.close()


def test_merged_command_runs_before_grandchild_integration_but_cannot_approve_it(tmp_path):
    from _support import git
    from test_slice_merge import child_of, deliver, setup_project

    from forchat.workflows.command_scope import parse_command_scope
    from forchat.workflows.delivery.delivery_commands import DeliveryPlan, delivery_command_problem
    from forchat.workflows.slice_reconciliation import before_integration

    rt,root,project = setup_project(tmp_path)
    try:
        path = project/"check.py"
        path.write_text("print('verified at the approved revision')")
        git(project,"add","--","check.py")
        git(project,"commit","-qm","prepare")
        head = rt.worktree_factory.revision(project)
        root.dispatch_preflight = {"integration_base":head}
        lead,_ = child_of(rt, root, "lead")
        child,checkout = child_of(rt,lead,"nested")
        deliver(rt,child,checkout,"nested.txt")
        command = ["python","check.py"]
        plan = DeliveryPlan(head, parse_command_scope([command]), work_pending=True)
        assert child.id in before_integration(rt,root)
        assert not delivery_command_problem(rt,root,{"command":command},plan)
        assert child.id in before_integration(rt,root)
        path.write_text("print('changed')")
        assert "未提交" in delivery_command_problem(rt,root,{"command":command},plan)
        assert "只能" in delivery_command_problem(rt,root,{"command":["python","other.py"]},plan)
    finally:
        rt.log.close()


@pytest.mark.parametrize("checkpoints",["summary",{"summary":0}])
def test_coordinator_cannot_overwrite_its_frozen_screenshot_while_verifying_it(tmp_path, monkeypatch, checkpoints):
    import hashlib

    from PIL import Image
    from test_requirement_driven import _case
    pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("FORCHAT_VISION", "1")
    target = ".screenshots/result.png"
    page = "index.html"
    check = {"checks":[{"name":"page","script":"test_page.py"}],"candidate_files":[page,target]}
    capture = {"action":"interact","path":page,"checkpoints":checkpoints,"settle_ms":0,"height":480}
    report = _report("summary")
    report[1]["case_results"].update(_report("page")[1]["case_results"])
    local = _scope("page", page)
    source = "<html><head><title>Proof</title></head><body><h1>Shared document</h1></body></html>"
    rt,root=_run(tmp_path,{
        "n001-root":[
            [("dispatch", {"acceptance_cases":[_case("summary",visual=True),_case("page")],
                           "children":[{"task":"prepare","acceptance_cases":["page"]}], "wait":True})],
            [("wait",{"worker_ids":["n002-work"],"until":"all"})],
            [("run_checks", {"check_scope":check})],
            [("browser",{**capture,"width":640})],
            [("dispatch",{"children":[{"template":"reviewer","task":"Review this page"}],"wait":True})],
            [report]],
        "n002-work":[
            _write_and_commit("prepare", {page:source,"test_page.py":"assert True"}),
            [("browser",{"action":"interact","path":page,"output":target,"height":480,"width":960,"settle_ms":0})],
            [("bash",{"command":["git","add","-f","--",target]}),
             ("bash",{"command":["git","commit","-m","product shot"]})],
            [("run_checks",local)],[_report("page")]],
        "n003-reviewer":[[("run_checks",{})],[("browser",{**capture,"width":720})],[report]],
    })
    try:
        assert root.report.verdict=="PASS",root.report.summary
        rootdir = rt.workspace.root
        for path,width in ((target,960),(".screenshots/n001-root/result.png",640),
                           (".screenshots/n003-reviewer/result.png",720)):
            with Image.open(rootdir/path) as shot:
                assert shot.width == width
        assert root.check_receipt.candidates[target]==hashlib.sha256((rootdir/target).read_bytes()).hexdigest()
        assert not rt.log.query(type="checks_invalidated", worker_id=root.id)
    finally:
        rt.log.close()


def test_failed_independent_review_keeps_development_open_and_reuses_both_owners(tmp_path):
    passed = _report("export")
    failure = ("report", {"verdict": "FAIL", "summary": "Export fails on new data",
                          "unresolved": ["Only the sample works."]})
    check = _scope("export", "model.py")
    rt, root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children": [{"task": "Export", "acceptance_cases": ["export"]}], "wait": True})],
            [("run_checks", {"check_scope": check})],
            [("dispatch", {"children": [{"template":"reviewer","task":"Review"}], "wait": True})],
            [failure],
            [("send", {"worker_id":"n002-work", "message":"Fix new data.", "after_delivery":1})],
            [("wait", {"worker_ids":["n002-work"]})],
            [("run_checks", {})],
            [("send", {"worker_id":"n003-reviewer", "message":"Recheck new data.", "after_delivery":1})],
            [("wait", {"worker_ids":["n003-reviewer"]})], [passed],
        ],
        "n002-work": [
            _write_and_commit("first", {"model.py":"result=1", "test_export.py":"assert True"}),
            [("run_checks",check)], [passed],
            _write_and_commit("fix", {"model.py":"result=2"}),
            [("run_checks",{})], [passed],
        ],
        "n003-reviewer": [[("run_checks", {})], [failure], [("run_checks", {})], [passed]],
    })
    try:
        assert root.report.verdict == "PASS" and len(rt.workers) == 3
        assert rt.workers["n002-work"].delivery == rt.workers["n003-reviewer"].delivery == 2
        assert (rt.workspace.root / "model.py").read_text() == "result=2"
        review = rt.log.query(type="report", worker_id="n003-reviewer")
        assert [r["report"]["verdict"] for r in review] == ["FAIL", "PASS"]
        pending, = rt.log.query(type="report_repair_requested", worker_id=root.id)
        assert review[0]["ts"] <= pending["ts"] < review[1]["ts"]
        assert "n003-reviewer" in pending["reason"] and "原负责人" in pending["reason"]
        results = [v["tool_execution"] for v in rt.log.query(type="tool_result", worker_id=root.id)
                   if v["tool"] == "report"]
        assert results == ["pending", "ok"]
        final, = rt.log.query(type="report", worker_id=root.id)
        assert final["ts"] > review[1]["ts"]
        assert len({e["tools_sha256"] for e in rt.log.query(type="round_start", worker_id=root.id)}) == 1
        assert not root.pending_repair
    finally:
        rt.log.close()


@pytest.mark.parametrize("read_only", [False, True])
def test_readonly_failure_ends_while_development_accepts_only_a_grounded_blocker(tmp_path, read_only):
    from test_requirement_plan import _specs, _workflow

    from forchat.primitives import Runtime, WorkerInstance
    from forchat.primitives.types import Report
    from forchat.providers import FakeProvider
    from forchat.tool_bridge import build

    rt = Runtime(_workflow(), FakeProvider([]), tmp_path / "run", external_tools=build())
    try:
        root = WorkerInstance("n001-root", "root", "The required device is unavailable")
        root.status = "running"
        root.dispatch_preflight = {"verify_existing": read_only}
        review = WorkerInstance("n002-reviewer", "reviewer", "Check", parent_id=root.id)
        review.status = "failed"
        review.report = Report(worker_id=review.id, status="failed", summary="Missing proof", verdict="FAIL")
        rt.workers = {root.id: root, review.id: review}
        rt._root_id = root.id
        template = rt.wf.workers["root"]
        payload = {"summary": "Missing proof", "unresolved": ["device required"], "verdict": "FAIL"}
        rt._tool_report(root, template, payload)
        if not read_only:
            assert root.report is None and root.pending_repair
            assert "blocker" in _specs(rt, root)["report"]["properties"]
            blocker = {"reason": "No device", "evidence_quote": "invented hardware error", "resume_when": "device ready"}
            rt._tool_report(root, template, {**payload, "blocker": blocker})
            assert not root.report
            blocker["evidence_quote"] = root.task
            rt._tool_report(root, template, {**payload, "blocker": blocker})
            assert rt.log.query(type="report_repair_blocked")
        assert root.report.verdict == "FAIL"
        assert bool(rt.log.query(type="report_repair_requested")) is not read_only
    finally:
        rt.log.close()
