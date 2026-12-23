"""Deployment receipts follow actual HTTP validation and the accepted tree."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from test_server import _manager

from forchat.input_snapshot import tree_sha256
from forchat.project_deploy import DeploymentConflict, ProjectDeployments
from forchat.project_deploy_remote import REMOTE_PROGRAM
from forchat.project_deploy_transport import pinned_ssh_argv, ssh_command, target_settings
from forchat.server import _make_handler
from forchat.session_store import SessionStore

_WINDOWS_POINTER = """
def active(self):
    return read_json(self.control / "fixture-current.json")

def point(self, version):
    write_json(self.control / "fixture-current.json", version)

Releases.active, Releases.point = active, point
"""


@pytest.mark.parametrize("kind", ("deployment", "binding"))
def test_project_state_reader_and_writer_do_not_overlap_file_handles(tmp_path, monkeypatch, kind):
    sessions = SessionStore(tmp_path / ".sessions")
    project_id = sessions.create_project("部署状态")["id"]
    if kind == "deployment":
        writer = ProjectDeployments(SimpleNamespace(sessions=sessions))
        observer = ProjectDeployments(SimpleNamespace(sessions=sessions))
        path = writer._record(project_id)
        publish = writer._write
        def read_state():
            return observer.state(project_id)
    else:
        from forchat.project_tasks import ProjectTasks
        from forchat.project_tasks import _write as publish
        observer = ProjectTasks(SimpleNamespace(), sessions)
        path = observer.root / project_id / "binding.json"
        def read_state():
            return observer._state(path.parent)
    previous = {"target": None, "current": None, "previous": None, "history": []}
    updated = {**previous, "target": {"host": "fixture.invalid"}}
    publish(path, previous)
    read_open, release_read, write_start, write_finish = (Event() for _ in range(4))
    read_text = Path.read_text

    def hold_file_read(current, *args, **kwargs):
        if current != path:
            return read_text(current, *args, **kwargs)
        with current.open(encoding="utf-8") as stream:
            read_open.set()
            assert release_read.wait(4)
            return stream.read()

    def commit():
        write_start.set()
        try:
            publish(path, updated)
        finally:
            write_finish.set()

    monkeypatch.setattr(Path, "read_text", hold_file_read)
    with ThreadPoolExecutor(max_workers=2) as pool:
        reading = pool.submit(read_state)
        try:
            assert read_open.wait(4)
            writing = pool.submit(commit)
            assert write_start.wait(4)
            assert not write_finish.wait(0.2)
        finally:
            release_read.set()
        assert reading.result(timeout=4) == previous
        writing.result(timeout=4)
    assert read_state() == updated


def test_project_deployment_gates_rolls_back_and_keeps_history(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    remote = root / "remote"
    remote.mkdir()
    snapshots = {}
    for number in (1, 2, 3):
        version = f"project-maintenance-{number:016x}"
        snapshot = root / version
        site = snapshot / "site"
        site.mkdir(parents=True)
        (site / "index.html").write_bytes(f"<h1>Version {number}</h1>".encode())
        (site / "asset.css").write_bytes(b"body {color: black}")
        snapshots[version] = (snapshot, {
            "number": number, "accepted_sha256": tree_sha256(snapshot),
        })
    v1, v2, v3 = snapshots
    (snapshots[v3][0] / "site" / "index.html").write_bytes(b"tampered")
    bad_version = {v2}
    connections = []
    first_transfer = Event()
    allow_transfer = Event()

    class Website(BaseHTTPRequestHandler):
        def do_GET(self):
            if os.name == "nt":
                pointer = remote / ".forchat" / "fixture-current.json"
                version = json.loads(pointer.read_text(encoding="utf-8")) if pointer.exists() else None
            else:
                pointer = remote / "current"
                version = pointer.readlink().name if pointer.is_symlink() else None
            if self.path != "/" or version is None or version in bad_version:
                self.send_error(503)
                return
            data = (remote / ".forchat" / "releases" / version / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    def local_transport(_target, args, package: Path | None = None):
        # Windows cannot create symbolic links on this test host. Use a local
        # atomic pointer just for that platform, while running the same remote
        # program's staging, version checks, HTTP probes and error recovery.
        program = REMOTE_PROGRAM
        if os.name == "nt":
            program = program.rsplit("\nmain()\n", 1)[0] + "\n" + _WINDOWS_POINTER + "\nmain()"
        args = dict(args, remoteDirectory=str(remote))
        if args["action"] != "probe":
            connections.append(args["versionId"])
            if len(connections) == 1:
                first_transfer.set()
                assert allow_transfer.wait(9)
        receipt = subprocess.run([sys.executable, "-c", program, json.dumps(args, ensure_ascii=True)],
                                 input=package.read_bytes() if package else b"", capture_output=True, timeout=12)
        assert receipt.returncode == 0, receipt.stderr.decode("utf-8", errors="replace")
        return json.loads(receipt.stdout.decode("utf-8").removeprefix("FORCHAT_DEPLOYMENT "))

    manager = _manager(root)
    sessions = SessionStore(root / ".sessions")
    project = sessions.create_project("待发布网站")["id"]
    handler = _make_handler(manager)

    def accepted_version(project_id, version_id):
        if project_id != project or version_id not in snapshots:
            raise LookupError("项目没有这个已验收版本。")
        return snapshots[version_id]

    monkeypatch.setattr(manager.project_tasks, "accepted_version", accepted_version, raising=False)
    manager.project_tasks.deployment = ProjectDeployments(manager.project_tasks, ship=local_transport)
    key = root / "id_ed25519"
    hostkeys = root / "known_hosts"
    key.write_text("test key", encoding="utf-8")
    hostkeys.write_text("test host key", encoding="utf-8")

    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as api, ThreadingHTTPServer(("127.0.0.1", 0), Website) as site:
        service_threads = [Thread(target=server.serve_forever, daemon=True) for server in (api, site)]
        for thread in service_threads:
            thread.start()
        endpoint = f"http://127.0.0.1:{api.server_port}/projects/{project}/deployment"
        target = {"host": "ssh.fixture.invalid", "port": 22, "username": "publisher",
                  "siteDirectory": "site", "remoteDirectory": "/srv/project", "healthUrl": f"http://127.0.0.1:{site.server_port}/",
                  "identityFile": str(key), "knownHostsFile": str(hostkeys)}

        def call(suffix="", payload=None, headers=None):
            with urlopen(Request(endpoint + suffix, data=None if payload is None else json.dumps(payload).encode(),
                                 headers=headers or {}), timeout=5) as response:
                return response.status, json.load(response)

        def deployment(action, version=None, during=None):
            status, request = call("/" + action, {"versionId": version} if version else {})
            assert status == 202
            if during is not None:
                during(request["id"])
            expire = time.monotonic() + 12
            while time.monotonic() < expire:
                _, state = call()
                latest = state["history"][0]
                assert latest["id"] == request["id"]
                if latest["status"] != "running":
                    return state, latest
                time.sleep(0.02)
            raise AssertionError("deployment did not finish")

        try:
            assert call()[1] == {"target": None, "current": None, "previous": None, "history": []}
            with pytest.raises(HTTPError) as denied:
                call("", target, {"Origin": "https://outside.invalid", "Sec-Fetch-Site": "cross-site"})
            assert denied.value.code == 403
            assert call("", target) == (200, {"target": target, "current": None, "previous": None, "history": []})
            found = call("/probe", {})[1]
            assert found["ok"] and not found["current"]
            assert not (remote / ".forchat").exists()

            def while_publishing(job_id):
                try:
                    assert first_transfer.wait(4)
                    observer = ProjectDeployments(manager.project_tasks)
                    assert observer.state(project)["history"][0]["id"] == job_id
                    assert observer.state(project)["history"][0]["status"] == "running"
                    with pytest.raises(DeploymentConflict):
                        observer.configure(project, target)
                    with pytest.raises(DeploymentConflict):
                        observer.start(project, "publish", v2)
                    process = subprocess.run([
                        sys.executable, "-c",
                        "import json, sys; from types import SimpleNamespace; "
                        "from forchat.session_store import SessionStore; "
                        "from forchat.project_deploy import ProjectDeployments; "
                        "store = SessionStore(sys.argv[1]); "
                        "service = ProjectDeployments(SimpleNamespace(sessions=store)); "
                        "print(json.dumps(service.state(sys.argv[2])))",
                        str(root / ".sessions"), project,
                    ], check=True, capture_output=True, encoding="utf-8", errors="replace", timeout=6)
                    observed = json.loads(process.stdout)["history"][0]
                    assert observed["id"] == job_id and observed["status"] == "running"
                finally:
                    allow_transfer.set()

            state, receipt = deployment("publish", v1, during=while_publishing)
            assert receipt["status"] == "published" and receipt["version"] == "v1"
            assert receipt["checks"][-1] == {"phase": "publish", "status": 200, "ok": True}
            assert state["current"]["versionId"] == v1

            state, receipt = deployment("publish", v2)
            assert receipt["status"] == "rolled_back"
            assert [check["status"] for check in receipt["checks"]] == [None, 503, 200]
            assert state["current"]["versionId"] == v1
            bad_version.clear()
            state, receipt = deployment("publish", v2)
            assert state["current"]["versionId"] == v2
            assert state["previous"]["versionId"] == v1
            call("/detach", {"host": target["host"]})
            call("", target)
            found = call("/probe", {})[1]
            assert found["ok"] and found["current"]["versionId"] == v2
            assert found["checks"][0]["status"] == 200 and call()[1]["previous"]["versionId"] == v1
            state, receipt = deployment("rollback")
            assert receipt["status"] == "rolled_back" and state["current"]["versionId"] == v1
            assert receipt["checks"][-1]["phase"] == "rollback"

            for invalid in ("unaccepted", v3):
                state, receipt = deployment("publish", invalid)
                assert receipt["status"] == "failed" and state["current"]["versionId"] == v1
            assert connections == [v1, v2, v2, v1]
            with pytest.raises(HTTPError) as conflict:
                call("", dict(target, host="other.fixture.invalid"))
            assert conflict.value.code == 409
            restored = ProjectDeployments(manager.project_tasks).state(project)
            assert restored == call()[1] and len(restored["history"]) == 6
            # This write models a process exiting after journaling its requested
            # deployment and releasing its OS lease without a final receipt.
            restored["history"][0]["status"] = "running"
            record = manager.project_tasks.deployment.root / project / "state.json"
            record.write_text(json.dumps(restored), encoding="utf-8")
            recovered = ProjectDeployments(manager.project_tasks).state(project)
            assert recovered["history"][0]["status"] == "failed"
            assert "请求中断" in recovered["history"][0]["error"]
        finally:
            allow_transfer.set()
            for server, thread in zip((api, site), service_threads):
                server.shutdown()
                thread.join(timeout=2)
            handler.stop_triggers()


def test_ssh_target_keeps_host_key_verification(tmp_path, monkeypatch):
    monkeypatch.setattr("forchat.project_deploy_transport.shutil.which", lambda name: "/bin/ssh")
    key = tmp_path / "owner key"
    known = tmp_path / "known hosts"
    for item in (key, known):
        item.write_text("fixture", encoding="utf-8")
    target = {"host": "example.invalid", "username": "publisher", "remoteDirectory": "/srv/site",
              "siteDirectory": "site", "healthUrl": "https://example.invalid", "identityFile": str(key),
              "knownHostsFile": str(known)}
    checked = target_settings(target)
    assert target_settings(dict(target, siteDirectory="frontend/dist"))["siteDirectory"] == "frontend/dist"
    args = ssh_command(checked, {"healthUrl": checked["healthUrl"]})
    assert checked["healthUrl"] == "https://example.invalid/"
    assert args[:3] == ["/bin/ssh", "-F", "none"]
    assert "StrictHostKeyChecking=yes" in args and "ForwardAgent=no" in args
    assert args[-4:-1] == ["-l", "publisher", "example.invalid"] and str(key) in args
    assert f'UserKnownHostsFile="{known.as_posix()}"' in args
    for bad in (dict(target, host="-o"), dict(target, remoteDirectory="/srv/../etc"),
                dict(target, siteDirectory="../../private"), dict(target, healthUrl="https://u:p@example.invalid/")):
        with pytest.raises(ValueError):
            target_settings(bad)


def test_pinned_ssh_keeps_a_windows_account_as_one_login_argument(tmp_path, monkeypatch):
    monkeypatch.setattr("forchat.project_deploy_transport.shutil.which", lambda name: "/bin/ssh")
    key, known = (tmp_path / name for name in ("identity key", "known hosts"))
    for file in (key, known):
        file.write_text("fixture", encoding="utf-8")
    target = {"host": "desktop.fixture.invalid", "username": "Fixture Owner", "port": 2200,
              "identityFile": str(key), "knownHostsFile": str(known)}
    args = pinned_ssh_argv(target)
    assert args[-3:] == ["-l", "Fixture Owner", "desktop.fixture.invalid"]
    assert args[:8] == ["/bin/ssh", "-F", "none", "-T", "-p", "2200", "-i", str(key)]
    assert {"StrictHostKeyChecking=yes", "BatchMode=yes", "IdentitiesOnly=yes", "UpdateHostKeys=no",
            "GlobalKnownHostsFile=none", f'UserKnownHostsFile="{known.as_posix()}"', "ClearAllForwardings=yes",
            "ForwardAgent=no", "ForwardX11=no"}.issubset(args)
    for field, invalid in (("host", "-oHostKeyAlias=other"), ("username", "someone@else"),
                           ("username", "Fixture Owner\nother"), ("port", True),
                           ("identityFile", "../private-key"), ("knownHostsFile", str(tmp_path))):
        with pytest.raises(ValueError):
            pinned_ssh_argv({**target, field: invalid})
