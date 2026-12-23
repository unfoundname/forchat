"""Owner operations use the SSH target of a single project and real server receipts."""

import time
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from forchat.project_deploy import DeploymentConflict, ProjectDeployments
from forchat.session_store import SessionStore


def target(tmp_path: Path):
    key, known = tmp_path / "test-key", tmp_path / "known_hosts"
    key.write_text("fixture", encoding="utf-8")
    known.write_text("fixture", encoding="utf-8")
    return dict(
        host="staging.example.invalid",
        port=22,
        username="publisher",
        identityFile=str(key),
        knownHostsFile=str(known),
        remoteDirectory="/srv/example",
        siteDirectory="dist",
        healthUrl="https://example.invalid/",
    )


def test_probe_only_reports_the_pinned_host_and_never_publishes_a_release(tmp_path):
    sessions = SessionStore(tmp_path / ".sessions")
    project = sessions.create_project("test")["id"]
    jobs = []

    def ship(config, request, package=None):
        jobs.append(request["action"])
        assert config["host"] == "staging.example.invalid" and package is None
        assert request["projectId"] == project
        return {
            "status": "connected",
            "system": "Linux",
            "hostname": "staging-1",
            "current": None,
            "previous": None,
        }

    deployment = ProjectDeployments(SimpleNamespace(sessions=sessions), ship=ship)
    with pytest.raises(DeploymentConflict):
        deployment.probe(project)
    deployment.configure(project, target(tmp_path))
    status = deployment.probe(project)
    assert status["hostname"] == "staging-1" and status["checkedAt"] > 0
    assert jobs == ["probe"]
    assert deployment.state(project)["current"] is None
    assert deployment.state(project)["history"] == []
    changed = dict(target(tmp_path), host="another.example.invalid")
    deployment.configure(project, changed)
    assert not deployment.state(project).get("connection")


def application(tmp_path, label, *, fail=False):
    bundle = tmp_path / (label + ".zip")
    with ZipFile(bundle, "w") as archive:
        archive.writestr(
            "start.py",
            "raise SystemExit(7)"
            if fail
            else f"import time\nprint('running {label}', flush=True)\ntime.sleep(80)\n",
        )
    return bundle


def test_frozen_receiver_skips_python_store_alias(monkeypatch, tmp_path):
    from forchat import remote_application as app

    monkeypatch.setattr(app.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app.shutil, "which", lambda name: name + ".exe")
    monkeypatch.setattr(app, "python_fallback", lambda name, path: path if name == "python" else None)
    assert app._command(tmp_path / "main.py")[0] == "python.exe"
    monkeypatch.setattr(app, "python_fallback", lambda *_: None)
    with pytest.raises(ValueError, match="Python"):
        app._command(tmp_path / "main.py")


def test_remote_app_rolls_back_on_failed_start_and_stops_only_its_process(tmp_path):
    from forchat.project_deploy_transport import file_digest
    from forchat.remote_application import ApplicationHost

    host = ApplicationHost(tmp_path / "receiver", "start.py")

    def publish(label, prior, fail=False):
        bundle = application(tmp_path, label, fail=fail)
        request = dict(
            action="publish",
            projectId="p-1",
            expectedVersionId=prior,
            release={"versionId": label, "version": label, "digest": "b" * 64},
            archiveSha256=file_digest(bundle),
        )
        return host.perform(request, bundle)

    def manage(verb, current):
        return host.perform(dict(action=verb, projectId="p-1", expectedVersionId=current))

    try:
        assert publish("v1", None)["current"]["versionId"] == "v1"
        first = manage("status", "v1")["process"]
        assert first["status"] == "running" and "running v1" in first["log"]
        assert manage("start", "v1")["process"]["pid"] == first["pid"]
        assert manage("stop", "v1")["process"]["status"] == "stopped"
        assert manage("restart", "v1")["process"]["status"] == "running"
        assert publish("v2", "v1")["previous"]["versionId"] == "v1"
        with pytest.raises(ValueError, match="版本"):
            manage("stop", "v1")
        assert manage("rollback", "v2")["current"]["versionId"] == "v1"
        failed = publish("v3", "v1", fail=True)
        assert failed["status"] == "rolled_back"
        assert failed["current"]["versionId"] == "v1"
        assert "running v1" in failed["process"]["log"]
        assert "7" in failed["error"]
        with pytest.raises(ValueError, match="项目"):
            host.perform(dict(action="stop", projectId="p-2", expectedVersionId="v1"))
    finally:
        host.close()
    reopened = ApplicationHost(tmp_path / "receiver", "start.py")
    try:
        result = reopened.perform(dict(action="status", projectId="p-1", expectedVersionId="v1"))
        assert result["current"]["versionId"] == "v1"
        assert result["process"]["status"] == "stopped"
    finally:
        reopened.close()


def _through_loopback(code, request, bundle=None):
    import socket

    from forchat.remote_link import connect_stream, parse_pairing

    port, identity, secret = parse_pairing(code)
    with socket.create_connection(("127.0.0.1", port), timeout=8) as stream:
        with stream.makefile("rb") as read, stream.makefile("wb") as write:
            return connect_stream(secret, request, bundle, read, write, identity=identity)


def test_project_authority_connects_two_instances_without_persisting_codes_or_logs(tmp_path, monkeypatch):
    from test_desktop_authority import service

    from forchat.input_snapshot import tree_sha256

    def bridge(config, request, package=None):
        return _through_loopback(config["receiverCode"], request, package)

    source = tmp_path / "accepted"
    source.mkdir()
    package = application(source, "app")
    snapshot = {"number": 1, "accepted_sha256": tree_sha256(source)}
    with service(tmp_path / "sender") as (api, manager), service(tmp_path / "recipient") as (peer, other):
        tasks = manager.project_tasks
        project = tasks.sessions.create_project("source")["id"]
        dest = other.project_tasks.sessions.create_project("receiving")["id"]
        local = "/projects/" + project + "/deployment"
        remote = "/projects/" + dest + "/deployment"

        def accepted(pid, vid):
            if pid != project or vid != "r-1":
                raise LookupError("未验收")
            return source, snapshot

        monkeypatch.setattr(tasks, "accepted_version", accepted)
        tasks.deployment = ProjectDeployments(tasks, ship=bridge)

        def op(action, body=None):
            receipt = api(local + "/" + action, body or {}, expect=202)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                state = api(local)
                latest = state["history"][0]
                assert latest["id"] == receipt["id"]
                if latest["status"] != "running":
                    return state, latest
                time.sleep(0.05)
            raise AssertionError("远程操作未完成")

        peer(remote + "/receive", {"entry": "../../app.py"}, expect=400)
        auth = peer(remote + "/receive", {"entry": "start.py"})["code"]
        assert "code" not in peer(remote)["receiver"]
        peer(remote + "/receive", {"entry": "start.py"}, expect=409)
        config = target(tmp_path)
        for key in ("siteDirectory", "remoteDirectory", "healthUrl"):
            del config[key]
        config.update(kind="application", archivePath="app.zip", receiverCode=auth)
        api(local, {**config, "archivePath": "../app.zip"}, expect=400)
        assert api(local, config)["paired"]
        assert auth not in str(api(local))
        api(local + "/start", {}, expect=409)
        connection = api(local + "/probe", {})
        assert connection["ok"] and connection["process"]["status"] == "stopped"
        api(local + "/desktop", {"operation": "request", "mode": "control"}, expect=409)
        assert op("publish", {"versionId": "unaccepted"})[1]["status"] == "failed"
        assert peer(remote)["receiver"]["current"] is None
        state, job = op("publish", {"versionId": "r-1"})
        assert job["status"] == "published" and state["current"]["version"] == "v1"
        assert api(local + "/status", {})["process"]["pid"] == peer(remote)["receiver"]["process"]["pid"]
        assert op("restart")[1]["status"] == "restarted"
        assert op("stop")[0]["connection"]["process"]["status"] == "stopped"
        assert op("start")[0]["connection"]["process"]["status"] == "running"
        # The peer's version changed between displaying the page and requesting stop.
        # Reconcile its actual status without retrying the mutating operation.
        from forchat.project_state import read_project_state, write_project_state

        ledger = tasks.deployment.root / project / "state.json"
        stale = read_project_state(ledger)
        stale["current"]["versionId"] = "outdated"
        write_project_state(ledger, stale)
        state, rejected = op("stop")
        assert rejected["status"] == "failed" and state["connection"]["ok"]
        assert state["current"]["versionId"] == "r-1"
        assert state["connection"]["process"]["status"] == "running"
        api(local + "/start", {"command": "echo forbidden"}, expect=400)
        api(local + "/publish", {"versionId": "r-1", "artifactIndex": -1}, expect=400)
        api(local + "/publish", {"versionId": "r-1", "artifactIndex": False}, expect=400)
        package.write_bytes(b"changed")
        assert op("publish", {"versionId": "r-1"})[1]["status"] == "failed"
        store = tasks.deployment.root / project / "state.json"
        record = store.read_text(encoding="utf-8")
        assert auth not in record and "running app" not in record and "receiverCode" not in record
        assert not ProjectDeployments(tasks).state(project)["paired"]
        assert not peer(remote + "/revoke", {})["enabled"]
        assert not api(local + "/status", {})["ok"]
        auth2 = peer(remote + "/receive", {"entry": "start.py"})["code"]
        assert auth2 != auth
        assert api(local, {**config, "receiverCode": auth2})["paired"]
        observation = api(local + "/probe", {})
        assert observation["current"]["version"] == "v1" and observation["process"]["status"] == "stopped"
        assert op("start")[1]["status"] == "started"
        api(local + "/detach", {"host": "another"}, expect=409)
        assert api(local + "/detach", {"host": config["host"]})["target"] is None
        assert peer(remote)["receiver"]["process"]["status"] == "running"
        peer(remote + "/revoke", {})
        assert "receiver" not in peer(remote)


def test_registered_delivery_archive_is_pinned_even_outside_the_source_tree(tmp_path):
    from forchat.input_snapshot import tree_sha256
    from forchat.project_deploy_transport import file_digest, release_bundle

    version = "project-maintenance-" + "a" * 16
    snapshot = tmp_path / "versions" / version
    evidence = tmp_path / "evidence" / version / "artifacts"
    snapshot.mkdir(parents=True)
    evidence.mkdir(parents=True)
    package = application(evidence, "desktop")
    sha = file_digest(package)
    record = {
        "run_id": version,
        "accepted_sha256": tree_sha256(snapshot),
        "artifacts": [
            {"path": "artifacts/desktop.zip", "name": "desktop.zip", "sha256": sha, "type": "archive"}
        ],
    }
    settings = {"kind": "application", "archivePath": ""}
    staging = tmp_path / "stage"
    staging.mkdir()
    with pytest.raises(ValueError):
        release_bundle(snapshot, record, settings, staging, 2)
    result, digest, html = release_bundle(snapshot, record, settings, staging, 0)
    assert result.parent == staging and digest == sha and html is None
    assert result.read_bytes() == package.read_bytes()
    package.write_bytes(b"changed delivery")
    with pytest.raises(ValueError, match="摘要"):
        release_bundle(snapshot, record, settings, staging, 0)


def test_desktop_only_pairing_and_archive_do_not_grant_application_rights(tmp_path, monkeypatch):
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    from test_desktop_authority import service

    from forchat import remote_desktop as desk

    monkeypatch.setattr(desk, "session_number", lambda: 9)
    monkeypatch.setattr(desk, "desktop_program", lambda: "mstsc.exe")
    monkeypatch.setattr(desk, "POLL_SECONDS", 0.05)
    with service(tmp_path / "desktop") as (api, manager):
        tasks = manager.project_tasks
        project = tasks.sessions.create_project("source")["id"]
        dest = tasks.sessions.create_project("reception")["id"]
        source = "/projects/" + project + "/deployment"
        remote = "/projects/" + dest + "/deployment"

        def send(target, req, package=None):
            return _through_loopback(target["receiverCode"], req, package)

        tasks.deployment = ProjectDeployments(tasks, ship=send)

        def activity():
            return next(p for p in api("/workspace")["projects"] if p["id"] == dest).get("remoteActivity")

        api(remote + "/receive", {"entry": "", "desktop": False}, expect=400)
        code = api(remote + "/receive", {"entry": "", "desktop": True})["code"]
        assert activity() == "receiving"
        assert code not in str(api("/workspace"))
        login = target(tmp_path)
        for k in ("remoteDirectory", "siteDirectory", "healthUrl"):
            del login[k]
        api(source, {**login, "kind": "application", "receiverCode": code})
        assert api(source + "/probe", {})["desktopAvailable"]
        api(source + "/publish", {"versionId": "r1"}, expect=409)
        with pytest.raises(ValueError, match="未开启应用"):
            _through_loopback(code, {"projectId": project, "action": "start"})
        req = api(source + "/desktop", {"operation": "request", "mode": "view"})
        assert req["status"] == "pending" and activity() == "incoming"
        assert req["invitation"] not in str(api("/workspace"))
        api(source + "/desktop", {"operation": "open", "invitation": req["invitation"]}, expect=400)
        foreign = Request(
            api.base + remote + "/decision",
            data=b"{}",
            headers={"Origin": "https://untrusted.invalid", "Sec-Fetch-Site": "cross-site"},
        )
        with pytest.raises(HTTPError) as denied:
            urlopen(foreign, timeout=5)
        assert denied.value.code == 403
        api(remote + "/decision", {"invitation": req["invitation"], "decision": "decline"})
        assert activity() == "receiving"
        api("/projects/" + dest + "/navigation", {"action": "archive"})
        assert not activity()
        assert not api(source + "/status", {})["ok"]
        api(remote + "/receive", {"entry": "app.py"}, expect=404)
        api("/projects/" + dest + "/navigation", {"action": "restore"})
        assert not api(remote).get("receiver")


def test_http_port_collision_and_bad_digest_do_not_launch_an_app(tmp_path):
    import socket

    from forchat.project_deploy_transport import file_digest
    from forchat.remote_application import ApplicationHost

    package = application(tmp_path, "collision")
    request = {
        "projectId": "p",
        "action": "publish",
        "versionId": "s1",
        "archiveSha256": "0" * 64,
        "release": {"versionId": "s1", "version": "v1", "digest": "b" * 64},
    }
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        host = ApplicationHost(tmp_path / "server", "start.py", sock.getsockname()[1])
        try:
            with pytest.raises(ValueError, match="摘要"):
                host.perform(request, package)
            response = host.perform({**request, "archiveSha256": file_digest(package)}, package)
            assert response["status"] == "failed" and "端口" in response["error"]
            assert response["process"]["status"] == "stopped"
            assert not list(host.root.glob("*.zip"))
        finally:
            host.close()


def test_pairing_is_scoped_and_revocable(tmp_path):
    from forchat.project_deploy_transport import file_digest
    from forchat.remote_link import Receiver, parse_pairing

    receiver = Receiver(tmp_path / "received", "start.py")
    check = {"action": "probe", "projectId": "one"}
    code = receiver.code
    try:
        assert _through_loopback(code, check)["entry"] == "start.py"
        assert parse_pairing(code)[0] > 0
        with pytest.raises(ValueError, match="授权"):
            _through_loopback(code[:-1] + ("A" if code[-1] != "A" else "B"), check)
        with pytest.raises(ValueError):
            _through_loopback(code, {**check, "action": "shell", "command": "ls"})
        with pytest.raises(ValueError):
            _through_loopback(code, {**check, "entry": "another.exe"})
        path = application(tmp_path, "one")
        publish = dict(
            check,
            action="publish",
            expectedVersionId=None,
            versionId="v1",
            release={"versionId": "v1", "version": "v1", "digest": "a" * 64},
            archiveSha256=file_digest(path),
        )
        assert _through_loopback(code, publish, path)["process"]["status"] == "running"
        with pytest.raises(ValueError, match="项目"):
            _through_loopback(code, dict(check, projectId="another"))
        assert "running one" in _through_loopback(code, {**check, "action": "status"})["process"]["log"]
        assert code not in str(receiver.state())
    finally:
        receiver.close()
    with pytest.raises(OSError):
        _through_loopback(code, check)


@pytest.mark.parametrize(
    "invalid", ["../walk", "root/..", "C:/temp", "/etc/passwd", "windows/NUL", "q:z", "file."]
)
def test_archive_cannot_write_beyond_the_selected_application(tmp_path, invalid):
    from forchat.project_deploy_transport import file_digest
    from forchat.remote_application import ApplicationHost

    archive = application(tmp_path, "bad")
    with ZipFile(archive, "a") as z:
        z.writestr(invalid, b"bad")
    host = ApplicationHost(tmp_path / "remote", "start.py")
    try:
        reply = host.perform(
            {
                "projectId": "test",
                "action": "publish",
                "expectedVersionId": None,
                "release": {"versionId": "v1", "version": "v1", "digest": "1" * 64},
                "archiveSha256": file_digest(archive),
            },
            archive,
        )
        assert reply["status"] == "failed" and not reply["current"]
        assert not (tmp_path / "remote" / "runtime" / "walk").exists()
    finally:
        host.close()
