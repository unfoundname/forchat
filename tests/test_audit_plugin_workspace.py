"""Desktop contract for the local audit workspace and its report session."""
import json
import sqlite3
import time
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from _support import git
from forchat.background_jobs import BackgroundJobs, JobArtifact, JobStep
from forchat.code_audit import step as audit_step
from forchat.plugin_registry import PluginRegistry, PluginValidationError
from forchat.primitives.store import execution_lock
from forchat.server import _make_handler
from forchat.session_store import SessionStore
from forchat.session_stream import _input
from test_server import ROOT, _manager


PLUGIN = "forchat-code-audit"
PROJECT = "local-audit"
ROUTE = f"/projects/{PROJECT}/audit/jobs"
OTHER_ROUTE = "/projects/other-audit/audit/jobs"


def test_installs_declarative_plugin_and_validates_surfaces(tmp_path):
    registry = PluginRegistry(tmp_path / "installed")
    source = ROOT / "plugins" / PLUGIN
    manifest = registry.install(source)
    assert manifest["contributes"]["pages"] == [{"id": "home", "title": "代码审计"}]
    tampered = {**manifest, "contributes": {**manifest["contributes"],
                                          "sidebar": [{"label": "Missing", "page": "unknown"}]}}
    with pytest.raises(PluginValidationError, match="declared page"):
        PluginRegistry.validate(tampered)


def test_host_recovers_project_jobs_and_starts_new_submissions(tmp_path, monkeypatch):
    repo = tmp_path / "source"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "main.py").write_text("enabled = True\n", encoding="utf-8")
    manager = _manager(tmp_path)
    SessionStore(tmp_path / ".sessions").ensure_projects([{"id": PROJECT, "name": "项目"}])
    jobs = BackgroundJobs(tmp_path)
    payload = {"repo": str(repo), "project_id": PROJECT, "project_name": "项目"}
    interrupted = jobs.submit(PLUGIN, payload)["id"]
    jobs.start_runner("previous-process", 123)
    assert jobs.claim_step("previous-process")["id"] == interrupted
    assert jobs.commit_step("previous-process", interrupted, audit_step(payload, {}))
    unrelated = jobs.submit("other-plugin", {})["id"]

    has_work = BackgroundJobs.has_work
    busy = True

    def busy_once(store, kind):
        nonlocal busy
        if busy:
            busy = False
            raise sqlite3.OperationalError("database is locked")
        return has_work(store, kind)

    monkeypatch.setattr(BackgroundJobs, "has_work", busy_once)
    handler = _make_handler(manager)
    manager.project_tasks.bind(PROJECT, str(repo))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"

    def read(path, data=None):
        body = json.dumps(data).encode() if data is not None else None
        with urlopen(Request(origin + path, data=body), timeout=5) as response:
            return json.load(response)

    def wait_completed(job_id):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            job = read(f"{ROUTE}/{job_id}")["job"]
            if job["status"] == "completed":
                return job
            time.sleep(0.04)
        pytest.fail(f"project job did not finish: {job['status']}")

    def wait_idle():
        deadline = time.monotonic() + 5
        while jobs.runner_status()["online"] and time.monotonic() < deadline:
            time.sleep(0.04)
        assert not jobs.runner_status()["online"]

    try:
        recovered = wait_completed(interrupted)
        assert recovered["attempts"] == 2
        assert jobs.get(unrelated)["status"] == "queued"
        # The embedded runner shuts down when its supported queue is empty.
        wait_idle()
        fresh = read(ROUTE, {"requestId": "fresh"})["job"]
        assert fresh["id"] != interrupted
        delivered = wait_completed(fresh["id"])
        assert delivered["attempts"] == 1
        assert recovered["result"]["source_revision"] == delivered["result"]["source_revision"]
        for job in (recovered, delivered):
            evidence = {item["name"]: item for item in job["artifacts"]}
            assert read(evidence["findings.json"]["url"])["scanned"] == 1
            with urlopen(origin + evidence["report.md"]["url"], timeout=5) as report:
                assert "项目 代码审计" in report.read().decode("utf-8")
        wait_idle()
        # A different host accepted this request and exited before dispatching it.
        orphan = jobs.submit(PLUGIN, payload)["id"]
        read(ROUTE)
        assert wait_completed(orphan)["result"]["scanned"] == 1
    finally:
        server.shutdown()
        server.server_close()
        handler.stop_triggers()
        thread.join(timeout=2)


@pytest.fixture
def external_executor(tmp_path):
    jobs = BackgroundJobs(tmp_path)
    # This fixture drives step publication explicitly as an external executor.
    with execution_lock(jobs.root):
        yield jobs


def test_audit_job_report_and_session_are_local_and_project_scoped(tmp_path, external_executor):
    jobs = external_executor
    manager = _manager(tmp_path)
    SessionStore(tmp_path / ".sessions").ensure_projects([
        {"id": PROJECT, "name": "本机项目"}, {"id": "other-audit", "name": "另一项目"},
        {"id": "duplicate-root", "name": "同目录项目"},
    ])
    handler = _make_handler(manager)
    manager.project_tasks.bind(PROJECT, str(ROOT.resolve()))
    other_repo = tmp_path / "other"
    other_repo.mkdir()
    git(other_repo, "init", "-q")
    manager.project_tasks.bind("other-audit", str(other_repo.resolve()))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"

    def request(path, data=None, **headers):
        encoded = None if data is None else json.dumps(data).encode()
        return urlopen(Request(origin + path, data=encoded, headers=headers), timeout=10)

    def call(path, data=None):
        with request(path, data) as response:
            return json.load(response)

    try:
        manifest = call("/plugins")["manifests"][PLUGIN]
        assert "sidebar" not in manifest["contributes"]
        assert call(ROUTE)["scope"] == {"name": ROOT.name}
        assert call("/projects/default/audit/jobs")["scope"] is None
        with pytest.raises(HTTPError) as unbound:
            call("/projects/default/audit/jobs", {})
        assert unbound.value.code == 400
        with pytest.raises(HTTPError) as old_global_workspace:
            call(f"/plugins/{PLUGIN}/jobs")
        assert old_global_workspace.value.code == 404
        assert not call(ROUTE)["runner"]["online"]
        with pytest.raises(HTTPError) as cross_site:
            request(ROUTE, {}, Origin="http://example.invalid")
        assert cross_site.value.code == 403
        assert cross_site.value.headers["Connection"] == "close"
        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=1)) as connection:
            connection.putrequest("POST", ROUTE)
            connection.putheader("Origin", "http://example.invalid")
            connection.putheader("Content-Length", "1000000")
            connection.endheaders()
            with connection.getresponse() as response:
                assert response.status == 403
                assert json.load(response) == {"error": "请在本机 ForChat 中使用代码审计"}
        assert call(ROUTE)["jobs"] == []
        with pytest.raises(HTTPError) as disallowed_source:
            call(ROUTE, {"repo": "other"})
        assert disallowed_source.value.code == 400
        job = call(ROUTE, {"requestId": "local-audit"})["job"]
        assert "payload" not in job and job["status"] == "queued"
        assert call(ROUTE, {"requestId": "local-audit"})["job"]["id"] == job["id"]
        assert call(OTHER_ROUTE)["jobs"] == []
        other = call(OTHER_ROUTE, {"requestId": "local-audit"})["job"]
        assert other["id"] != job["id"]
        assert call(f"{OTHER_ROUTE}/{other['id']}/pause", {})["job"]["status"] == "paused"
        assert call(f"{OTHER_ROUTE}/{other['id']}/stop", {})["job"]["status"] == "stopped"
        assert call(f"{OTHER_ROUTE}/{other['id']}/resume", {})["job"]["status"] == "stopped"
        for suffix, body in (("", None), ("/pause", {}), ("/resume", {}), ("/session", {}), ("/artifacts/report.md", None),
                             ("/artifacts/report.md?preview=office", None)):
            with pytest.raises(HTTPError) as cross_project:
                call(f"{OTHER_ROUTE}/{job['id']}{suffix}", body)
            assert cross_project.value.code == 404
        run = ROUTE + "/" + job["id"]
        assert call(run + "/pause", {})["job"]["status"] == "paused"
        assert call(run + "/resume", {})["job"]["status"] == "queued"
        with pytest.raises(HTTPError) as pending:
            call(run + "/session", {})
        assert pending.value.code == 409

        assert jobs.list(PLUGIN, limit=1, project_id=PROJECT)[0]["id"] == job["id"]
        jobs.start_runner("fixture-owner", 1)
        claimed = jobs.claim_step("fixture-owner")
        assert claimed["id"] == job["id"]
        assert claimed["payload"] == {"repo": str(Path(ROOT).resolve()),
                                       "project_id": PROJECT, "project_name": "本机项目"}
        checkpoint = {"cursor": 1}
        assert jobs.commit_step("fixture-owner", job["id"], JobStep(checkpoint, 1, 2, "已检查 1 / 2"))
        assert jobs.claim_step("fixture-owner")["checkpoint"] == checkpoint
        jobs.fail_step("fixture-owner", job["id"], "临时读取失败")
        assert call(run)["job"]["error"] == "临时读取失败"
        assert jobs.claim_step("fixture-owner") is None
        resumed = call(run + "/resume", {})["job"]
        assert (resumed["id"], resumed["status"], resumed["completed"], resumed["error"]) == (
            job["id"], "queued", 1, None,
        )
        assert call(run + "/resume", {})["job"] == resumed
        assert jobs.claim_step("fixture-owner")["checkpoint"] == checkpoint
        report = "# 本机 ForChat 源码报告\n\n发现 0 个问题。".encode()
        assert jobs.commit_step("fixture-owner", job["id"], JobStep(
            {"done": True}, 2, 2, "审计完成", done=True,
            artifacts=(JobArtifact("report.md", "text/markdown", report),),
        ))
        artifact = call(run)["job"]["artifacts"][0]
        assert call(run)["job"]["attempts"] == 2
        with request(artifact["url"]) as response:
            assert response.read() == report
            assert response.headers["X-Content-Type-Options"] == "nosniff"
        with pytest.raises(HTTPError) as invalid_office:
            request(artifact["url"] + "?preview=office")
        assert invalid_office.value.code == 422
        session = call(run + "/session", {})
        assert session["source"]["report"]["sha256"] == sha256(report).hexdigest()
        assert session["access_mode"] == "workspace"
        assert session["project_id"] == PROJECT
        assert call(run + "/session", {})["id"] == session["id"]
        stored = SessionStore(tmp_path / ".sessions")
        history = stored.get(session["id"])["messages"]
        history += [{"role": "user", "text": "后续讨论"}] * 41
        messages = _input(history, tmp_path, stored, session["id"])
        assert "发现 0 个问题" in messages[0]["content"] and len(messages) == 40

        with sqlite3.connect(jobs.path) as db:
            db.execute("UPDATE artifacts SET content = ? WHERE job_id = ?", (b"changed", job["id"]))
        with pytest.raises(HTTPError) as changed:
            request(artifact["url"])
        assert changed.value.code == 409
        with pytest.raises(HTTPError) as changed_office:
            request(artifact["url"] + "?preview=office")
        assert changed_office.value.code == 409
        with pytest.raises(HTTPError) as unverified:
            call(run + "/session", {})
        assert unverified.value.code == 409

        legacy = jobs.submit(PLUGIN, {"repo": str(ROOT.resolve())})
        assert jobs.claim_step("fixture-owner")["id"] == legacy["id"]
        assert jobs.commit_step("fixture-owner", legacy["id"], JobStep(
            {"done": True}, 1, 1, "历史审计完成", done=True,
            artifacts=(JobArtifact("report.md", "text/markdown", report),),
        ))
        assert call(f"{ROUTE}/{legacy['id']}")["job"]["id"] == legacy["id"]
        legacy_session = call(f"{ROUTE}/{legacy['id']}/session", {})
        assert legacy_session["project_id"] == PROJECT
        assert legacy_session["source"]["report"]["url"] == f"{ROUTE}/{legacy['id']}/artifacts/report.md"
        with request(legacy_session["source"]["report"]["url"]) as response:
            assert response.read() == report
        assert legacy["id"] not in {entry["id"] for entry in call(OTHER_ROUTE)["jobs"]}
        with pytest.raises(HTTPError) as wrong_legacy_session:
            call(f"{OTHER_ROUTE}/{legacy['id']}/session", {})
        assert wrong_legacy_session.value.code == 404
        manager.project_tasks.bind("duplicate-root", str(ROOT.resolve()))
        for path in (ROUTE, "/projects/duplicate-root/audit/jobs"):
            assert legacy["id"] not in {item["id"] for item in call(path)["jobs"]}
            with pytest.raises(HTTPError) as ambiguous_scope:
                call(f"{path}/{legacy['id']}")
            assert ambiguous_scope.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
        handler.stop_triggers()
        thread.join(timeout=2)
