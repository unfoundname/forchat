"""Exercise real trigger HTTP, seeded runs, linkage and connector delivery without external accounts."""
from __future__ import annotations

import base64
import importlib.util
import io
import json
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

from PIL import Image

from forchat.providers import FakeProvider, tool_chunks
from forchat.server import _make_handler
from forchat.server_manager import RunManager
from forchat.tool_bridge import build


def test_browser_evidence_dot_and_dingtalk_ingress(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_TRIGGERS_PATH", str(tmp_path / "trigger.db"))
    monkeypatch.delenv("FORCHAT_PLUGIN_TOKEN", raising=False)
    seen = []

    def respond(messages):
        seen.append(messages)
        if messages[-1]["role"] != "tool":
            return tool_chunks([("write_artifact", {"name": "note.md", "content": "13:12 · 单帧"})])
        return tool_chunks([("report", {"verdict": "PASS", "summary": "笔记已完成"})])

    manager = RunManager(tmp_path / "runs", tmp_path / "workflows", lambda: FakeProvider(respond),
                         external_tools_factory=build)
    handler = _make_handler(manager)
    http = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{http.server_port}"

    def request(route, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        with urlopen(Request(origin + route, data=data, headers={"Content-Type": "application/json"}), timeout=10) as res:
            return json.load(res)

    try:
        buffer = io.BytesIO()
        Image.new("RGB", (32, 18), "#ac9977").save(buffer, format="JPEG")
        encoded = base64.b64encode(buffer.getvalue()).decode()
        request("/sessions/dot", {})
        request("/sessions/dot/briefs", {"title": "不同任务的 brief", "body": "separate"})
        rule = request("/triggers/rules", {"name": "视频笔记", "source": "browser", "action": "dot"})["rule"]
        capture = {"rule_id": rule["id"], "type": "video", "page_url": "https://example.org/clip",
                   "position_seconds": 792, "note": "看这里的布局", "dedupe_key": "picked-frame",
                   "frames": [{"seconds": 792, "data_url": "data:image/jpeg;base64," + encoded}]}
        event = request("/plugins/browser/ingest", capture)["event"]
        assert request("/plugins/browser/ingest", capture)["duplicate"]
        until = time.monotonic() + 12
        while time.monotonic() < until:
            saved, = request("/triggers/events")["events"]
            if saved.get("run_id") and manager.status(saved["run_id"])["status"] == "done":
                break
            time.sleep(0.05)
        assert saved["status"] == "done" and saved["id"] == event["id"]
        assert saved["payload"]["frame_count"] == 1
        directory = manager.runs_root / saved["run_id"]
        source = directory / "workspace" / "source"
        assert (source / "frame-1.jpg").read_bytes() == buffer.getvalue()
        material = json.loads((source / "event.json").read_bytes())
        assert material["frames"] == [{"seconds": 792, "path": "source/frame-1.jpg"}]
        assert "data:image/" not in json.dumps(seen)
        note, = (directory / "artifacts").glob("*-note.md")
        assert note.read_text(encoding="utf-8") == "13:12 · 单帧"
        dot = request("/sessions/dot")
        assert dot["run_ids"] == [saved["run_id"]] and dot["briefs"][0]["run_id"] is None

        script = Path(__file__).resolve().parents[1] / "apps/dingtalk-bridge/bridge.py"
        spec = importlib.util.spec_from_file_location("dingtalk_bridge", script)
        bridge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bridge)
        rule = request("/triggers/rules", {"name": "群想法", "source": "webhook", "action": "inbox"})["rule"]
        key = request(f"/triggers/rules/{rule['id']}/key", {})["key"]
        address = bridge.hook_address(f"{origin}/triggers/hooks/{rule['id']}")
        data = bridge.message_event({"msgtype": "text", "msgId": "im-id", "text": {"content": " 想法 "},
                                     "sessionWebhook": "discard-me", "conversationId": "group-1"})
        assert data["text"] == "想法" and "sessionWebhook" not in data
        bridge.deliver(address, key, data)
        bridge.deliver(address, key, data)
        assert len([e for e in request("/triggers/events")["events"] if e.get("rule_id") == rule["id"]]) == 1
    finally:
        http.shutdown()
        http.server_close()
        handler.stop_triggers()
        thread.join()
