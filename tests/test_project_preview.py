"""A project starts and stops the exact selected Git version beside another preview."""
import json
import shutil
import sys
from hashlib import sha256
from http.server import ThreadingHTTPServer
from threading import Thread
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from forchat import subproc
from forchat.project_preview import ProjectPreviews
from forchat.project_tasks import ProjectTasks
from forchat.server import _make_handler
from forchat.session_store import SessionStore
from test_server import _manager


PROGRAM = """
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        data = json.dumps({"version": VERSION, "data": os.environ['DATA_DIR']}).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

HTTPServer((os.environ['HOST'], int(os.environ['PORT'])), Handler).serve_forever()
"""


def test_historical_batch_project_can_open_versions_without_becoming_accepted(tmp_path):
    manager = _manager(tmp_path)
    store = SessionStore(tmp_path / ".sessions")
    path = manager.runs_root / ".batches" / "0123456789ab" / "batch.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"projects": [
        {"id": "legacy-project", "attempts": [{"run_id": "batch-0123456789ab-0123456789ab"}]},
    ]}), encoding="utf-8")
    previews = ProjectPreviews(store, ProjectTasks(manager, store))
    assert previews.inventory("legacy-project") == {"configured": False, "versions": []}
    assert all(project["id"] != "legacy-project" for project in store.list_projects())
    with pytest.raises(LookupError):
        previews.inventory("unknown-project")


@pytest.mark.skipif(not shutil.which("git"), reason="Git is required for project previews")
def test_project_git_previews_and_evidence(tmp_path):
    repo = (tmp_path / "example").resolve()
    repo.mkdir()

    def git(*args):
        result = subproc.run(["git", *args], cwd=repo, timeout=20)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    git("init", "-b", "main")
    git("config", "user.name", "ForChat fixture")
    git("config", "user.email", "fixture@example.invalid")
    evidence = (tmp_path / "evidence").resolve()
    versions = []
    for branch, role in (("main", "delivered"), ("candidate", "candidate")):
        if branch != "main":
            git("switch", "-c", branch)
        (repo / "service.py").write_text(f"VERSION = {role!r}\n" + PROGRAM, encoding="utf-8")
        git("add", "service.py")
        git("commit", "-m", role)
        commit = git("rev-parse", "HEAD")
        report = evidence / commit / "report.md"
        report.parent.mkdir(parents=True)
        data = f"# {role} report".encode()
        report.write_bytes(data)
        versions.append({"commit": commit, "branch": branch, "role": role,
                         "report": {"checks": [{"name": role, "status": "PASS"}]},
                         "artifacts": [{"name": role, "type": "report", "path": f"{commit}/report.md",
                                        "sha256": sha256(data).hexdigest()}]})
    git("branch", "experiment", "main")
    (repo / "service.py").write_text("uncommitted change", encoding="utf-8")
    dirty = git("status", "--short")

    manager = _manager(tmp_path.resolve())
    store = SessionStore(tmp_path / ".sessions")
    project = store.create_project("版本预览")
    profiles = store.root / "project-previews"
    profiles.mkdir()
    (profiles / f"{project['id']}.json").write_text(json.dumps({
        "repo": str(repo), "evidenceRoot": str(evidence), "versions": versions,
        "launch": {"argv": [sys.executable, "service.py"], "health": "/health"},
    }), encoding="utf-8")
    handler = _make_handler(manager)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    route = f"/projects/{project['id']}"

    def call(path, payload=None):
        request = Request(origin + path, data=None if payload is None else json.dumps(payload).encode(),
                          headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=20) as response:
                return json.loads(response.read())
        except HTTPError as exc:
            raise AssertionError(exc.read().decode()) from exc

    def inventory():
        return call(route + "/versions")["versions"]

    try:
        records = inventory()
        assert [row["role"] for row in records] == ["delivered", "candidate"]
        urls = [row["report"]["url"] for row in records]
        assert len(set(urls)) == 2
        for record, original in zip(records, versions):
            preview = record["preview"]
            assert preview["status"] == "stopped"
            assert record["committedAt"] == int(git("show", "-s", "--format=%ct", original["commit"]))
            assert record["report"]["checks"][0]["status"] == "pass"
            call(route + "/previews", {"commit": original["commit"], "action": "start"})
        deadline = monotonic() + 12
        while monotonic() < deadline:
            records = inventory()
            if all(item["preview"]["status"] == "ready" for item in records):
                break
            sleep(0.05)
        previews = [item["preview"] for item in records]
        assert all(item["status"] == "ready" for item in previews), previews
        assert previews[0]["url"] != previews[1]["url"]
        data = []
        for item, artifact_path, name in zip(previews, urls, ("delivered", "candidate")):
            with urlopen(item["url"], timeout=5) as response:
                page = json.loads(response.read())
            assert page["version"] == name
            data.append(page["data"])
            with urlopen(origin + artifact_path, timeout=5) as response:
                assert response.read() == f"# {name} report".encode()
        assert data[0] != data[1]
        (evidence / versions[0]["commit"] / "report.md").write_text("changed", encoding="utf-8")
        with pytest.raises(HTTPError) as changed:
            urlopen(origin + urls[0], timeout=5)
        assert changed.value.code == 409
        call(route + "/previews", {"commit": versions[0]["commit"], "action": "stop"})
        assert [row["preview"]["status"] for row in inventory()] == ["stopped", "ready"]
        assert git("branch", "--show-current") == "candidate"
        assert git("status", "--short") == dirty
    finally:
        server.shutdown()
        server.server_close()
        handler.stop_triggers()
        thread.join(timeout=2)
