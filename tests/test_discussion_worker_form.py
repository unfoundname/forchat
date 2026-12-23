"""Conversation worker proposals persist independently of the finished template."""
from __future__ import annotations

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError

from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.providers import FakeProvider, tool_chunks
from forchat.server import _make_handler
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.tool_bridge import build


def test_worker_form_is_editable_and_saved_as_a_private_template(tmp_path, monkeypatch):
    storage = tmp_path / "sessions"
    monkeypatch.setattr("forchat.server.SessionStore", lambda _: SessionStore(storage))
    proposed = {
        "name": "前端动效验收",
        "description": "复现动效并核对各阶段。",
        "inputs": "页面地址和交互步骤。",
        "outputs": "帧拼图和检查报告。",
        "acceptance": "逐项核对固定时间点上的视觉变化。",
        "role": "复现交互并对指定时间点截图。\n" * 350,
        "tools": ["page_screenshot", "image_montage"],
    }

    def respond(messages):
        if not any(message["role"] == "tool" for message in messages):
            return tool_chunks([("create_worker", proposed)])
        return tool_chunks([("report", {"verdict": "PASS", "summary": "已预填 Worker 表单。"})])

    manager = RunManager(tmp_path / "runs", tmp_path / "workflows",
                         lambda: FakeProvider(respond), external_tools_factory=build)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    base = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(path, payload=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        try:
            response = urllib.request.urlopen(urllib.request.Request(base + path, data=data), timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, response.read()

    try:
        _, body = request("/sessions", {"title": "表单试用"})
        session = json.loads(body)
        session_path = "/sessions/" + session["id"]
        _, body = request(session_path + "/messages", {"role": "user", "text": "生成一个动效验收 Worker"})
        _, stream = request(session_path + "/reply-stream", {"message_id": json.loads(body)["id"]})
        frames = [json.loads(line[6:]) for line in stream.decode().splitlines() if line.startswith("data: ")]
        [form] = [entry["event"]["form"] for entry in frames
                  if entry.get("event", {}).get("type") == "worker_form"]
        [persistent] = [event["form"] for event in frames[-1]["message"]["events"]
                        if event["type"] == "worker_form"]
        assert form == persistent
        assert len(form["values"]["role"]) > 4000
        assert "saved" not in form
        assert not (storage / "worker-drafts").exists()

        save_path = f"{session_path}/worker-forms/{form['id']}"
        values = {**form["values"], "outputs": "帧拼图、时间戳清单和逐项检查报告。"}
        assert request(save_path, {"values": {**values, "tools": ["nonexistent_tool"]}})[0] == 400
        _, body = request("/sessions", {"title": "另一个会话"})
        other = json.loads(body)["id"]
        assert request(f"/sessions/{other}/worker-forms/{form['id']}", {"values": values})[0] == 404
        status, body = request(save_path, {"values": values})
        assert status == 200, body
        saved = json.loads(body)["form"]
        assert saved["values"] == values
        assert saved["saved"]["validation"] == "configuration-passed"
        assert all((storage / file).is_file() for file in saved["saved"]["files"])
        root = (storage / saved["saved"]["files"][0]).parent.parent
        worker = load_worker_catalog(root).get(form["id"])
        assert values["outputs"] in worker["role"]
        assert worker["tools"] == ["page_screenshot", "image_montage", "report"]
        assert request(save_path, {"values": values}) == (status, body)
        assert request(save_path, {"values": {**values, "name": "不覆盖"}})[0] == 409
        restored = SessionStore(storage).get(session["id"])
        assert [event["form"] for event in restored["messages"][-1]["events"]
                if event["type"] == "worker_form"] == [saved]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
