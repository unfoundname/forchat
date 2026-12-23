"""Scoped workflow edits travel through the desktop authoring HTTP route."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

from forchat.providers import FakeProvider
from forchat.server import _make_handler
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.workflow_registry import WorkflowRegistry


def test_workflow_node_revision_creates_disabled_validated_copy(tmp_path, monkeypatch):
    builtin = tmp_path / "builtin"
    package = builtin / "package"
    prompts = package / "prompts"
    prompts.mkdir(parents=True)
    (prompts / "root.md").write_text("Start with the original instructions.\n", encoding="utf-8")
    (package / "companion.txt").write_text("Companion artifact.", encoding="utf-8")
    (package / ".env").write_text("DEMO_TOKEN=test-only", encoding="utf-8")
    config = {
        "name": "Example workflow", "version": 4, "entry": "root",
        "workers": {
            "root": {"role_file": "prompts/root.md", "can_spawn": ["middle"], "tools": ["report"]},
            "middle": {"role": "Delegate.", "can_spawn": ["leaf"], "tools": ["report"]},
            "leaf": {"role": "Deliver.", "tools": ["report"]},
        },
    }
    source = package / "workflow.json"
    source.write_text(json.dumps(config), encoding="utf-8")
    installed = tmp_path / "installed"
    registry = WorkflowRegistry(builtin, installed, tmp_path / "workflow-state.json")
    monkeypatch.setattr("forchat.session_http._REGISTRY", registry)
    monkeypatch.setattr("forchat.server.SessionStore", lambda _: SessionStore(tmp_path / "sessions"))
    manager = RunManager(tmp_path / "runs", builtin, FakeProvider, extra_workflow_roots=[installed])
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    url = f"http://127.0.0.1:{server.server_address[1]}"

    def request(path, method="GET", payload=None, **headers):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url + path, data=data, method=method, headers=headers)
        try:
            response = urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.status, json.loads(response.read())

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        path = "/workflows/package/nodes/root"
        status, node = request(path)
        assert status == 200
        assert node["effective"]["role"] == "Start with the original instructions.\n"
        assert request("/workflows/package/nodes/missing")[0] == 404
        mutation = {"baseDigest": node["baseDigest"], "raw": node["raw"], "roleText": "Keep the source untouched.\n"}
        draft_route = path + "/draft"
        assert request(draft_route, "POST", mutation, Origin="https://example.invalid")[0] == 403
        for route, reason in (("/workflows/create", "跨站请求不能修改工作流"),
                              ("/workflows/package/evaluations", "跨站请求不能启动评测")):
            assert request(route, "POST", {}, Origin="https://example.invalid") == (403, {"error": reason})
        for announced_length in (1, 1_000_000):
            with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=1)) as connection:
                connection.putrequest("POST", draft_route)
                connection.putheader("Origin", "https://example.invalid")
                connection.putheader("Content-Length", str(announced_length))
                connection.endheaders()
                with connection.getresponse() as response:
                    assert response.status == 403
                    assert response.getheader("Connection") == "close"
                    assert json.load(response) == {"error": "跨站请求不能修改工作流"}
        assert not installed.exists()
        assert request(draft_route, "POST", {**mutation, "baseDigest": "stale"})[0] == 409
        for invalid in (
            {**node["raw"], "can_spawn": ["missing"]},
            {**node["raw"], "role_file": "../outside.md"},
            {**node["raw"], "scope": ["../"]},
        ):
            assert request(draft_route, "POST", {**mutation, "raw": invalid})[0] == 400
        assert not installed.exists()

        status, saved = request(draft_route, "POST", {
            **mutation, "raw": {**node["raw"], "can_spawn": ["middle", "leaf"]},
        })
        assert status == 201
        assert saved["version"] == 5
        assert saved["baseId"] == "package"
        assert saved["validation"] == "configuration-passed"
        assert "Keep the source untouched." in saved["diff"]
        assert json.loads(source.read_text(encoding="utf-8")) == config
        assert (prompts / "root.md").read_text(encoding="utf-8") == node["effective"]["role"]

        draft = installed / saved["id"]
        assert (draft / "companion.txt").read_text(encoding="utf-8") == "Companion artifact."
        assert not (draft / ".env").exists()
        assert registry.get(saved["id"])["enabled"] is False
        assert json.loads((draft / "workflow-change.json").read_text(encoding="utf-8"))["validation"] == "pending"
        revision = json.loads((draft / "workflow.json").read_text(encoding="utf-8"))
        assert revision["workers"]["middle"] == config["workers"]["middle"]
        assert revision["workers"]["leaf"] == config["workers"]["leaf"]
        draft_detail = request(f"/workflows/{saved['id']}/nodes/root")[1]
        assert draft_detail["effective"]["can_spawn"] == ["middle", "leaf"]
        assert draft_detail["effective"]["role"] == mutation["roleText"]
        revision_path = f"/workflows/{saved['id']}/nodes/root/draft"
        status, changed = request(revision_path, "POST", {"baseDigest": draft_detail["baseDigest"],
                                  "raw": draft_detail["raw"], "roleText": "Stage two."})
        assert status == 201
        registry.reload()
        status, history = request(f"/workflows/{changed['id']}/history")
        assert status == 200
        assert [row["id"] for row in history["revisions"]] == [changed["id"], saved["id"], "package"]
        current, prior, _ = history["revisions"]
        assert current["baseDigest"] == draft_detail["baseDigest"] and current["baseId"] == saved["id"]
        assert prior["baseDigest"] == node["baseDigest"] and prior["diff"] == saved["diff"]
        assert prior["validation"] == "configuration-passed" and prior["evaluation"] == "pending"
        assert not any("path" in row for row in history["revisions"])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
