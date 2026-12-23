"""Session workflow selections survive reload and resolve to the displayed definition."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

from forchat.providers import FakeProvider, tool_chunks
from forchat.server import _make_handler
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.workflow_registry import WorkflowRegistry


def test_session_workflow_binding(tmp_path, monkeypatch):
    builtin = tmp_path / "builtin"
    installed = tmp_path / "installed"
    for root, name in (
        (builtin, "minimal"), (installed, "verify-package"), (installed, "disabled"),
    ):
        package = root / name / "workflow.json"
        package.parent.mkdir(parents=True)
        package.write_text(json.dumps({
            "name": name, "version": 2, "entry": "root",
            "workers": {
                "root": {"role": "Report when finished.", "tools": ["report"], "can_spawn": ["target"]},
                "target": {"role": "Report when finished.", "tools": ["report"], "require_check_receipt": True},
            },
        }), encoding="utf-8")
    registry = WorkflowRegistry(builtin, installed, tmp_path / "workflow-state.json")
    registry.set_enabled("disabled", False)
    monkeypatch.setattr("forchat.session_http._REGISTRY", registry)
    history = tmp_path / "sessions"
    monkeypatch.setattr("forchat.server.SessionStore", lambda _: SessionStore(history))
    manager = RunManager(
        tmp_path / "runs", builtin,
        lambda: FakeProvider(lambda _: tool_chunks([("report", {"verdict": "PASS", "summary": "Test run complete."})])),
        extra_workflow_roots=[installed],
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    url = f"http://127.0.0.1:{server.server_address[1]}"

    def request(path, method="GET", payload=None, **headers):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request_obj = urllib.request.Request(url + path, data=data, method=method, headers=headers)
        try:
            response = urllib.request.urlopen(request_obj, timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.status, json.loads(response.read())

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, response = request("/workflow-templates")
        assert status == 200
        templates = {item["id"]: item for item in response["templates"]}
        definition = templates["verify-package"]
        assert definition["enabled"] is True
        assert definition["version"] == 2
        assert definition["edges"] == [{"from": "root", "to": "target"}]
        assert next(node for node in definition["nodes"] if node["name"] == "target")["requiresCheckReceipt"]
        assert templates["disabled"]["enabled"] is False

        assert request("/sessions", "POST", {"workflow_id": "disabled"})[0] == 400
        status, session = request("/sessions", "POST", {"title": "流程试用", "workflow_id": "verify-package"})
        assert status == 201
        path = f"/sessions/{session['id']}"
        assert session["workflow_id"] == "verify-package"
        assert request("/sessions")[1]["sessions"][0]["workflow_id"] == "verify-package"
        assert request(path)[1]["workflow_id"] == "verify-package"
        assert SessionStore(history).get(session["id"])["workflow_id"] == "verify-package"

        for invalid in ({}, {"workflow_id": "unknown"}, {"workflow_id": []}):
            assert request(path, "PATCH", invalid)[0] == 400
        assert request(path, "PATCH", {"workflow_id": None}, Origin="https://example.invalid")[0] == 403
        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=1)) as connection:
            connection.putrequest("PATCH", path)
            connection.putheader("Origin", "https://example.invalid")
            connection.putheader("Content-Length", "1")
            connection.endheaders()
            with connection.getresponse() as refused:
                assert refused.status == 403
                assert refused.getheader("Connection") == "close"
                assert json.load(refused) == {"error": "跨站请求不能修改会话"}
        assert request(path)[1]["workflow_id"] == "verify-package"
        assert request("/sessions/unknown", "PATCH", {"workflow_id": None})[0] == 404

        status, started = request(path + "/start", "POST", {"goal": "Use chosen definition"})
        assert status == 202
        assert started["id"].startswith("verify-package-")
        assert request(path)[1]["run_ids"] == [started["id"]]
        status, override = request(path + "/start", "POST", {"workflow": "minimal", "goal": "Explicit choice"})
        assert status == 202 and override["id"].startswith("minimal-")

        assert request(path, "PATCH", {"workflow_id": None}) == (200, {"workflow_id": None})
        saved = SessionStore(history).get(session["id"])
        assert saved["workflow_id"] is None
        assert saved["run_ids"] == [started["id"], override["id"]]
        status, fallback = request(path + "/start", "POST", {"goal": "Use legacy default"})
        assert status == 202 and fallback["id"].startswith("minimal-")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
