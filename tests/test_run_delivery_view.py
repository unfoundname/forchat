import hashlib
import io
import json
import sys
from contextlib import closing
from os import utime
from time import monotonic, sleep, time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from forchat import project_versions
from forchat.cli_status import show_run_report
from forchat.project_versions import freeze_version_evidence
from forchat.primitives.store import EventLog
from forchat.primitives.run_delivery import RunDeliveryProjection, delivery_file
from forchat.primitives.worker_events import project_worker_events
from forchat.providers import FakeProvider, tool_chunks
from forchat.run_download import run_download
from forchat.run_report import write_run_report
from forchat.server_manager import RunManager
from forchat.run_workspace import RunWorkspaceIndex


def test_live_delivery_uses_the_configured_reviewer_before_run_finishes(tmp_path):
    (tmp_path/"workflow.json").write_text(json.dumps({
        "name":"audit","entry":"lead","workers":{
            "lead":{"role":"Manage.","tools":["spawn","wait_workers","report"],
                    "can_spawn":["signer"],"required_review":"signer"},
            "signer":{"role":"Review.","tools":["report"]}}}))
    index = RunWorkspaceIndex()
    with closing(EventLog(tmp_path)) as log:
        log.append("worker_created", worker_id="lead", template="lead",parent=None, task="Review")
        log.append("worker_started", worker_id="lead", delivery=1)
        initial = index.snapshot(tmp_path)
        assert initial["delivery"]["review"]["status"] == "not_started"
        log.append("worker_created",worker_id="n003",template="signer",parent="lead",task="Audit")
        log.append("worker_started",worker_id="n003",delivery=1)
        live = index.snapshot(tmp_path)
        assert not live["finished"]
        assert live["delivery"]["review"] == {"template":"signer","worker":"n003","number":1,
                                              "status":"running","verdict":None}


def test_delivery_exposes_current_failure_and_does_not_mistake_an_auditor_for_the_reviewer(tmp_path):
    (tmp_path/"workflow.json").write_text(json.dumps({
        "name":"approval","entry":"lead","workers":{
            "lead":{"role":"Manage.","tools":["spawn","wait_workers","report"],
                    "can_spawn":["checker","signer"],"required_review":"signer"},
            "checker":{"role":"Audit.","tools":["report"]},"signer":{"role":"Verify.","tools":["report"]}}}))
    log=EventLog(tmp_path)
    try:
        for worker,template in (("lead","lead"),("n002-work","checker")):
            log.append("worker_created",worker_id=worker,template=template,
                       parent=None if worker=="lead" else "lead",task="reviewer")
            log.append("worker_started",worker_id=worker,delivery=1)
        log.append("checks_result",worker_id="n002-work",delivery=1,passed=False,
                   detail="wrong commit",failed_checks=["Build"],check_names=["Build","Assets"],
                   items=[{"name":"Build","status":"fail","exit_code":1,"elapsed_ms":345}])
        log.append("worker_done",worker_id="n002-work",delivery=1,status="failed")
        log.append("report",worker_id="n002-work",delivery=1,report={"verdict":"PARTIAL","unresolved":["HEAD moved"]})
        log.append("worker_done",worker_id="lead",delivery=1,status="failed")
        log.append("report",worker_id="lead",delivery=1,report={"verdict":"PARTIAL","summary":"Review",
                   "case_results":{"No extra commit":{"status":"failed","observation":"Unexpected edit"}},
                   "unresolved":["Changed input"],"evidence":["see report"],"decisions":["keep old version"]})
        log.append("run_finished",status="failed")
        data=RunWorkspaceIndex().snapshot(tmp_path)["delivery"]
        assert data["review"] == {"status":"not_started","template":"signer"}
        assert data["unresolved"] == ["Changed input"] and data["evidence"] == ["see report"]
        assert data["decisions"] == ["keep old version"]
        check,=data["checks"]
        assert check["names"]==["Build"] and check["items"][0]["exit_code"]==1
        assert check["detail"]=="wrong commit" and check["unresolved"]==["HEAD moved"]
    finally:
        log.close()


def test_real_handoff_manifest_and_scoped_downloads(tmp_path):
    run = tmp_path / "case"
    workspace = run / "workspace"
    workspace.mkdir(parents=True)
    payload = "正文".encode("utf-8")
    (workspace / "文档.txt").write_bytes(payload)
    (workspace / "private.txt").write_text("unrelated")
    receipt = {"delivery": 1, "baseline": "b", "checks": [{"name": "测试", "script": "check.py"}],
               "candidate_files": {"文档.txt": hashlib.sha256(payload).hexdigest()}}
    manifest = {"baseline": "b", "files": receipt["candidate_files"]}
    (workspace / "release.json").write_text(json.dumps(manifest), encoding="utf-8")
    log = []

    def emit(kind, worker=None, **data):
        log.append({"type": kind, "worker_id": worker, "ts": len(log) + 1, **data})

    emit("worker_created", "lead", template="lead", parent=None)
    emit("worker_created", "qa", template="qa", parent="lead")
    emit("worker_started", "qa")
    # Archived histories may have been moved since this worker ran.
    emit("workspace_worker", "qa", path=".runs/case/workspace")
    emit("checks_result", "qa", passed=True, receipt=receipt)
    emit("worker_done", "qa", status="done")
    emit("report", "qa", report={"verdict": "PASS", "check_receipt": receipt})
    emit("worker_created", "integration", template="integration", parent="lead",
         dispatch_preflight={"check_receipt": {**receipt, "worker_id": "qa"}})
    emit("worker_done", "integration", status="done")
    emit("report", "integration", report={"artifacts": ["release.json", "文档.txt", "../other.txt"]})
    emit("report", "lead", report={"verdict": "PASS", "summary": "交付"})
    emit("worker_done", "lead", status="done")
    emit("run_finished", status="done")

    def projected():
        projection = RunDeliveryProjection()
        for e in log:
            projection.apply(e)
        return projection.result(project_worker_events(log), run)

    delivery = projected()
    assert delivery["summary"] == "交付" and delivery["verdict"] == "PASS"
    assert delivery["checks"][0]["status"] == "signed" and delivery["checks"][0]["names"] == ["测试"]
    assert delivery["handoffs"][0]["matched"]
    assert delivery["manifests"][0]["files"] == receipt["candidate_files"]
    files = {f["path"]: f for f in delivery["files"]}
    assert files["../other.txt"]["location"] is None
    assert files["文档.txt"]["sha256"] == receipt["candidate_files"]["文档.txt"]
    manager = SimpleNamespace(runs_root=tmp_path, graph=lambda *args, **kwargs: {"delivery": delivery})

    def download(name, query=""):
        sink = Mock(wfile=io.BytesIO())
        sink.path = f"/runs/case/delivery-files/{name}{query}"
        run_download(sink, manager, ["", "runs", "case", "delivery-files", *name.split("/")])
        return sink

    valid = download("workspace/文档.txt")
    valid.send_response.assert_called_once_with(200)
    assert valid.wfile.getvalue() == payload
    # A writer can keep editing a workspace during the download. Serve the
    # authenticated bytes and the announced length even across that boundary.
    candidate = workspace / "文档.txt"
    sink = Mock(wfile=io.BytesIO())
    sink.end_headers.side_effect = lambda: candidate.write_bytes(b"new contents")
    run_download(sink, manager, ["", "runs", "case", "delivery-files", "workspace", "文档.txt"])
    assert sink.wfile.getvalue() == payload
    sink.send_header.assert_any_call("Content-Length", str(len(payload)))
    candidate.write_bytes(payload)
    raw = workspace / "public.log"
    raw.write_bytes(b"first")
    manager.artifact_path = lambda run, name: raw
    sink = Mock(wfile=io.BytesIO())
    sink.end_headers.side_effect = lambda: raw.write_bytes(b"first and appended")
    run_download(sink, manager, ["", "runs", "case", "artifacts", "public.log"])
    assert sink.wfile.getvalue() == b"first"
    for name in ("workspace/private.txt", "workspace/../secret", "%2e%2e/x", "tools.jsonl"):
        assert download(name)._json.call_args.args[0] == 404
    (workspace / "文档.txt").write_text("changed")
    assert download("workspace/文档.txt")._json.call_args.args[0] == 409
    (workspace / "release.json").write_text('{"files":{},"baseline":"b"}')
    assert projected()["manifests"] == []

    # A later check in a legacy same-delivery journal can verify new bytes before
    # the worker publishes a report for them.
    (workspace / "release.json").write_text(json.dumps(manifest), encoding="utf-8")
    rechecked = {"baseline": "b", "checks": receipt["checks"],
                 "candidate_files": {"文档.txt": hashlib.sha256(candidate.read_bytes()).hexdigest()}}
    emit("checks_result", "qa", delivery=1, passed=True, receipt=rechecked)
    newer = projected()
    assert newer["checks"][0]["status"] == "passed"
    assert newer["checks"][0]["files"] == rechecked["candidate_files"]
    assert not newer["handoffs"][0]["matched"]
    assert newer["manifests"] == []
    assert next(file for file in newer["files"] if file["path"] == "文档.txt")["sha256"] == receipt["candidate_files"]["文档.txt"]
    manager.graph = lambda *args, **kwargs: {"delivery": newer}
    assert download("workspace/文档.txt")._json.call_args.args[0] == 409

    emit("report", "qa", delivery=1, report={"verdict": "PASS", "check_receipt": {"delivery": 1, **rechecked}})
    signed_again = projected()
    assert signed_again["checks"][0]["status"] == "signed"
    assert not signed_again["handoffs"][0]["matched"]
    manager.graph = lambda *args, **kwargs: {"delivery": signed_again}
    assert download("workspace/文档.txt").wfile.getvalue() == candidate.read_bytes()
    older_digest = receipt["candidate_files"]["文档.txt"]
    new_digest = rechecked["candidate_files"]["文档.txt"]
    assert download("workspace/文档.txt", f"?sha256={older_digest}")._json.call_args.args[0] == 409
    assert download("workspace/文档.txt", f"?sha256={new_digest}").wfile.getvalue() == candidate.read_bytes()
    assert download("workspace/文档.txt", "?sha256=invalid")._json.call_args.args[0] == 400
    assert download("workspace/private.txt", f"?sha256={new_digest}")._json.call_args.args[0] == 404

    emit("checks_invalidated", "qa")
    changed = projected()
    assert changed["checks"][0]["status"] == "invalidated" and not changed["handoffs"][0]["matched"]
    emit("worker_followup_requested", "qa", delivery=2)
    assert projected()["checks"] == []
    assert delivery_file(run, "../case/workspace/private.txt") is None


def test_graph_lists_only_submitted_attachments_for_the_workers_current_delivery(tmp_path):
    manager = RunManager(tmp_path, tmp_path / "workflows", lambda: None)
    file = "artifacts/n002-review-code-review.md"
    run = tmp_path / "code-change"
    with closing(EventLog(run)) as log:
        log.append("worker_created", worker_id="n002-review", template="review", parent="lead")
        log.append("worker_started", worker_id="n002-review", delivery=1)
        log.artifact("n002-review-code-review.md", "review of candidate A")
        log.append("worker_artifact_written", worker_id="n002-review", delivery=1, path=file,
                   sha256=hashlib.sha256(b"review of candidate A").hexdigest())
        assert "report_attachments" not in manager.graph(run.name)["nodes"][0]
        log.append("report", worker_id="n002-review", delivery=1,
                   report={"summary": "Reviewed", "artifacts": [file, "workspace/unrelated.py"]})
        assert manager.graph(run.name)["nodes"][0]["report_attachments"] == [file]
        handler = Mock(wfile=io.BytesIO())
        run_download(handler, manager, ["", "runs", run.name, "delivery-files", *file.split("/")])
        handler.send_response.assert_called_once_with(200)
        assert handler.wfile.getvalue() == b"review of candidate A"
        log.append("worker_followup_requested", worker_id="n002-review", delivery=2)
        assert "report_attachments" not in manager.graph(run.name)["nodes"][0]


def test_report_published_after_terminal_snapshot_is_downloadable(tmp_path, monkeypatch):
    run = tmp_path / "published-later"
    run.mkdir()
    stamp = time()
    journal = run / "events.jsonl"
    journal.write_text(json.dumps({"type": "run_finished", "ts": stamp, "status": "done"}) + "\n", encoding="utf-8")
    manager = RunManager(tmp_path, tmp_path / "workflows", lambda: None)
    first = manager.graph(run.name, timeline=True)
    assert first["delivery"]["report_file"] is None

    def request_report():
        handler = Mock(wfile=io.BytesIO())
        run_download(handler, manager, ["", "runs", run.name, "delivery-files", "report.md"])
        return handler

    request_report()._json.assert_called_once_with(404, {"error": "artifact not found"})
    report = write_run_report(run)
    with monkeypatch.context() as cached:
        def no_rebuild(*args):
            raise AssertionError("report publication must not rebuild the delivery projection")

        cached.setattr(RunDeliveryProjection, "result", no_rebuild)
        second = manager.graph(run.name, timeline=True, revision=first["revision"])
        assert second["unchanged"] and second["report_file"] == "report.md"
        handler = request_report()
        handler.send_response.assert_called_once_with(200)
        assert handler.wfile.getvalue() == report.read_bytes()

    with journal.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"type": "run_resumed", "ts": stamp + 1}) + "\n")
    assert manager.graph(run.name, timeline=True)["delivery"]["report_file"] is None
    request_report()._json.assert_called_once_with(404, {"error": "artifact not found"})


@pytest.mark.parametrize("old_report_touched", [False, True])
def test_a_quick_continuation_does_not_publish_the_preceding_markdown(
    tmp_path, capsys, monkeypatch, old_report_touched,
):
    run = tmp_path / "runs" / "resumed"
    log = EventLog(run)
    manager = RunManager(run.parent, tmp_path / "workflows", lambda: None)
    first_end = time() - 2.0
    second_end = first_end + 0.3
    try:
        log.append("worker_created", worker_id="root", template="lead", ts=first_end - 1)
        log.append("worker_started", worker_id="root", delivery=1, ts=first_end - 0.9)
        log.append("report", worker_id="root", delivery=1, ts=first_end - 0.05,
                   report={"verdict": "PASS", "summary": "First phase summary"})
        log.append("worker_done", worker_id="root", delivery=1, status="done", ts=first_end - 0.01)
        log.append("run_finished", status="done", ts=first_end)
        old = write_run_report(run)
        preceding = old.read_bytes()
        utime(old, (first_end + 0.01, first_end + 0.01))
        assert manager.graph(run.name, timeline=True)["delivery"]["report_file"] == "report.md"

        log.append("run_resumed", ts=first_end + 0.02)
        log.append("worker_started", worker_id="root", delivery=2, ts=first_end + 0.03)
        log.append("report", worker_id="root", delivery=2, ts=second_end - 0.05,
                   report={"verdict": "PASS", "summary": "New phase summary"})
        log.append("worker_done", worker_id="root", delivery=2, status="done", ts=second_end - 0.01)
        log.append("run_finished", status="done", ts=second_end)
        if old_report_touched:
            utime(old, (second_end + 0.01, second_end + 0.01))
        sink = Mock(wfile=io.BytesIO())
        run_download(sink, manager, ["", "runs", run.name, "delivery-files", "report.md"])
        sink._json.assert_called_once_with(404, {"error": "artifact not found"})
        if old_report_touched:
            assert show_run_report(run) == 0
            console = capsys.readouterr().out
            assert "New phase summary" in console and "First phase summary" not in console
            assert old.read_bytes() == preceding
            identify = project_versions._archive_run_report

            def replace_after_selection(run, view):
                approved = identify(run, view)
                old.write_bytes(preceding)
                return approved

            monkeypatch.setattr(project_versions, "_archive_run_report", replace_after_selection)

        project = tmp_path / "project"
        files = freeze_version_evidence(project, run, {}, finished_at=second_end)
        assert [item["path"] for item in files] == ["report.md"]
        archived = (project / "evidence" / run.name / "report.md").read_text(encoding="utf-8")
        assert "New phase summary" in archived and "First phase summary" not in archived
        visible = manager.graph(run.name, timeline=True)["delivery"]["report_file"]
        assert visible == (None if old_report_touched else "report.md")
    finally:
        log.close()


def test_legacy_report_matches_final_summary_and_download_is_bound_to_the_checked_bytes(tmp_path, monkeypatch):
    run = tmp_path / "legacy"
    log = EventLog(run)
    stamp = time() - 1.0
    try:
        log.append("worker_created", worker_id="root", template="lead", ts=stamp - 3)
        log.append("report", worker_id="root", ts=stamp - 0.5,
                   report={"verdict": "PASS", "summary": "Final legacy summary"})
        log.append("worker_done", worker_id="root", status="done", ts=stamp - 0.1)
        log.append("run_finished", status="done", ts=stamp, elapsed=3, total_tokens=42, budget_limit=100)
        report = write_run_report(run)
        lines = report.read_bytes().splitlines(keepends=True)
        legacy = b"".join(lines[:1] + lines[2:])
        report.write_bytes(legacy)
        utime(report, (stamp - 0.4, stamp - 0.4))
        manager = RunManager(tmp_path, tmp_path / "workflows", lambda: None)
        graph = manager.graph(run.name, timeline=True)["delivery"]
        assert graph["report_file"] == "report.md" and graph["report_sha256"] == hashlib.sha256(legacy).hexdigest()

        graph_for_download = manager.graph

        def replace_after_probe(*args, **kwargs):
            snapshot = graph_for_download(*args, **kwargs)
            report.write_bytes(b"Different report replaced the validated contents.")
            return snapshot

        monkeypatch.setattr(manager, "graph", replace_after_probe)
        sink = Mock(wfile=io.BytesIO())
        run_download(sink, manager, ["", "runs", run.name, "delivery-files", "report.md"])
        assert sink._json.call_args.args[0] == 409 and sink.wfile.getvalue() == b""
    finally:
        log.close()


@pytest.mark.parametrize("legacy", [False, True], ids=["ordered", "timestamp-only"])
def test_distinct_completions_at_the_same_time_select_the_correct_report(tmp_path, legacy):
    run = tmp_path / "runs" / "project-maintenance-0000000000000001"
    log = EventLog(run)
    stamp = time() - 2
    manager = RunManager(run.parent, tmp_path / "workflows", lambda: None)

    def finish(number, summary):
        fields = {"worker_id": "root", "delivery": number}
        log.append("worker_started", **fields)
        log.append("report", report={"verdict": "PASS", "summary": summary}, **fields)
        log.append("worker_done", status="done", **fields)
        log.append("run_finished", status="done", ts=stamp)

    try:
        log.append("worker_created", worker_id="root", template="lead")
        finish(1, "Earlier phase")
        report = write_run_report(run)
        if legacy:
            lines = report.read_text(encoding="utf-8").splitlines()
            lines[1] = f"<!-- forchat-run-finished: {stamp.hex()} -->"
            report.write_text("\n".join(lines) + "\n", encoding="utf-8")
        assert manager.graph(run.name, timeline=True)["delivery"]["report_file"] == "report.md"
        workspace = run / "workspace"
        workspace.mkdir()
        (workspace / "delivery.txt").write_bytes(b"Equivalent candidate across phases.")
        expected = {"delivery.txt": hashlib.sha256((workspace / "delivery.txt").read_bytes()).hexdigest()}
        pending = tmp_path / "pending"
        pending.mkdir()
        fields = {"reviewer": "root", "expected": expected, "number": 1, "finished_at": stamp}
        prepared = project_versions.prepare_version_record(pending, run, {}, {}, **fields)
        if legacy:
            prepared.pop("finished_order")
        project_versions.store_version_proof(pending, run, prepared, expected, stamp, project_state={})
        log.append("run_resumed")
        finish(2, "Newest phase")
        assert manager.graph(run.name, timeline=True)["delivery"]["summary"] == "Newest phase"
        sink = Mock(wfile=io.BytesIO())
        run_download(sink, manager, ["", "runs", run.name, "delivery-files", "report.md"])
        sink._json.assert_called_once_with(404, {"error": "artifact not found"})
        with pytest.raises(ValueError, match="阶段记录"):
            project_versions.prepare_version_record(pending, run, {}, {}, **fields)

        project = tmp_path / "project"
        files = freeze_version_evidence(project, run, {}, finished_at=stamp)
        assert [item["path"] for item in files] == ["report.md"]
        archived = (project / "evidence" / run.name / "report.md").read_bytes()
        assert b"Newest phase" in archived and b"Earlier phase" not in archived
        downloaded = Mock(wfile=io.BytesIO())
        run_download(downloaded, manager, ["", "runs", run.name, "delivery-files", "report.md"])
        downloaded.send_response.assert_called_once_with(200)
        assert downloaded.wfile.getvalue() == archived
    finally:
        log.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows open file handles disallow rename")
def test_completed_continuation_publishes_and_archives_a_report_while_its_predecessor_is_open(tmp_path):
    workflow = tmp_path / "workflows" / "publication"
    workflow.mkdir(parents=True)
    (workflow / "workflow.json").write_text(json.dumps({
        "name": "publication", "entry": "root",
        "workers": {"root": {"role": "Complete and report.", "tools": ["report"]}},
    }), encoding="utf-8")

    def provider(summary):
        return FakeProvider([tool_chunks([("report", {"verdict": "PASS", "summary": summary})])])

    manager = RunManager(tmp_path / "runs", workflow.parent, lambda: provider("First report"))
    identity = manager.start(workflow.name, "Initial stage")["id"]

    def wait_for_publication():
        deadline = monotonic() + 8
        while manager.scheduled_run_status(identity) is not None and monotonic() < deadline:
            sleep(0.01)
        assert manager.scheduled_run_status(identity) is None
        assert manager.status(identity)["status"] == "done"

    wait_for_publication()
    run = manager.runs_root / identity
    original = run / "report.md"
    with original.open("rb") as held_open:
        first = held_open.read()
        manager.provider_factory = lambda: provider("Continued report")
        assert manager.resume(identity, text="Next stage") is True
        wait_for_publication()
        held_open.seek(0)
        assert held_open.read() == first
        graph = manager.graph(identity, timeline=True)
        assert graph["delivery"]["report_file"] == "report.md"
        assert graph["delivery"]["report_source"] != original.name
        sink = Mock(wfile=io.BytesIO())
        run_download(sink, manager, ["", "runs", identity, "delivery-files", "report.md"])
        sink.send_response.assert_called_once_with(200)
        sink.send_header.assert_any_call("Content-Disposition", "attachment; filename*=UTF-8''report.md")
        downloaded = sink.wfile.getvalue()
        assert b"Continued report" in downloaded and b"First report" not in downloaded

        finished = project_worker_events(EventLog.iter_existing(run, require_complete=True)).finished
        project = tmp_path / "project"
        records = freeze_version_evidence(project, run, graph["delivery"], finished_at=finished["ts"])
        assert [record["path"] for record in records] == ["report.md"]
        assert (project / "evidence" / identity / "report.md").read_bytes() == downloaded

    manager.provider_factory = lambda: provider("Later report")
    assert manager.resume(identity, text="Later stage") is True
    wait_for_publication()
    assert manager.graph(identity, timeline=True)["delivery"]["report_source"] == original.name
    assert b"Later report" in original.read_bytes()
def test_bound_workspace_artifact_only_serves_archived_bytes(tmp_path):
    candidate = tmp_path / "project"
    candidate.mkdir()
    (candidate / "manual.md").write_text("edited after run", encoding="utf-8")
    (candidate / "late.md").write_text("after run only", encoding="utf-8")
    run = tmp_path / "runs" / "run"
    archive = run / "workspace"
    archive.mkdir(parents=True)
    (archive / "manual.md").write_text("at delivery", encoding="utf-8")
    events = [
        {"type": "workspace_created", "root": str(candidate), "ts": 1},
        {"type": "worker_created", "worker_id": "root", "template": "root", "parent": None, "ts": 2},
        {"type": "workspace_worker", "worker_id": "root", "path": str(candidate), "ts": 3},
        {"type": "report", "worker_id": "root", "report": {"artifacts": ["manual.md", "late.md"]}, "ts": 4},
    ]
    projection = RunDeliveryProjection()
    for event in events:
        projection.apply(event)
    rows = projection.result(project_worker_events(events), run)["files"]
    locations = {row["path"]: row["location"] for row in rows}
    assert locations == {"manual.md": "workspace/manual.md", "late.md": None}
    assert delivery_file(run, locations["manual.md"]).read_text(encoding="utf-8") == "at delivery"


