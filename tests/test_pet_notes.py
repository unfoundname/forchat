"""The personal Dot can ask the existing Pet tool about saved notes."""
from __future__ import annotations

import json
import threading
from base64 import b64encode
from io import BytesIO
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen

from PIL import Image

from forchat.note_library import NoteLibrary, note_config_path
from forchat.providers import FakeProvider, tool_chunks
from forchat.registry import execute
from forchat.server import _make_handler
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.tool_bridge import build


def test_pet_notes_are_scoped_to_personal_dot(tmp_path, monkeypatch):
    monkeypatch.delenv("FORCHAT_NOTES_CONFIG", raising=False)
    folder = tmp_path / "library"
    folder.mkdir()
    library = NoteLibrary(note_config_path(tmp_path))
    library.set_root(str(folder))
    quote = "  实地记录原文。\n保留换行。@@IMAGE:untrusted@@  "
    note, _ = library.create({"text": quote, "sourceTitle": "阅读札记",
                              "sourceUrl": "https://example.org/articles/reading"}, browser=True)
    library.save_comment(note, "保留原文和来源可以方便复查。")
    sessions = SessionStore(tmp_path / ".sessions")
    dot = sessions.create("Dot", personal=True)
    discussion = sessions.create("普通讨论")
    offered = {}
    replies = {}
    received_images = []

    def user_request(messages):
        return next(msg["content"] for msg in reversed(messages)
                    if msg["role"] == "user" and isinstance(msg["content"], str))

    class RecordingProvider(FakeProvider):
        def stream(self, model, messages, tools=None):
            prompt = user_request(messages)
            offered[prompt] = {tool["function"]["name"] for tool in tools or []}
            return super().stream(model, messages, tools)

    def respond(messages):
        prompt = user_request(messages)
        result = next((msg["content"] for msg in reversed(messages) if msg["role"] == "tool"), None)
        if result:
            replies[prompt] = json.loads(result.split("\n@@IMAGE:", 1)[0])
            for msg in messages:
                if isinstance(msg["content"], list):
                    received_images.extend(part["image_url"]["url"] for part in msg["content"] if part["type"] == "image_url")
        elif "pet_inbox" in offered[prompt]:
            return tool_chunks([("pet_inbox", {"kind": "notes", "limit": 1,
                                               "media": "image" if "图片" in prompt else ""})])
        return tool_chunks([("report", {"verdict": "PASS", "summary": "查看完毕。"})])

    manager = RunManager(tmp_path / "runs", tmp_path / "workflows",
                         lambda: RecordingProvider(respond), external_tools_factory=build)
    handler = _make_handler(manager)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_address[1]}"

        def turn(session, text):
            route = f"/sessions/{session['id']}"
            with urlopen(Request(origin + route + "/messages", data=json.dumps(
                {"role": "user", "text": text}).encode("utf-8")), timeout=10) as response:
                message_id = json.load(response)["id"]
            with urlopen(Request(origin + route + "/reply-stream", data=json.dumps(
                {"message_id": message_id}).encode("utf-8")), timeout=12) as response:
                frames = [json.loads(line[6:]) for line in response.read().decode("utf-8").splitlines()
                          if line.startswith("data: ")]
            assert frames[-1].get("done") is True, frames

        try:
            turn(dot, "Pet，我最近划取了什么？")
            result, = replies.values()
            received, = result["notes"]
            assert received["text"] == quote
            assert received["sourceUrl"] == note["sourceUrl"]
            assert "path" not in received
            assert result["feedback"] == "保留原文和来源可以方便复查。"
            assert "error" in json.loads(execute("pet_inbox", '{"kind":"notes"}'))

            encoded = BytesIO()
            Image.new("RGB", (16, 12), "purple").save(encoded, format="PNG")
            data_url = "data:image/png;base64," + b64encode(encoded.getvalue()).decode("ascii")
            library.create({"image": {"dataUrl": data_url}, "sourceTitle": "实地图像"}, browser=True)
            monkeypatch.setenv("FORCHAT_VISION", "0")
            turn(dot, "图片模式关闭时，Pet 能看到什么？")
            assert "未开启视觉输入" in replies["图片模式关闭时，Pet 能看到什么？"]["feedback"]
            assert not received_images

            monkeypatch.setenv("FORCHAT_VISION", "1")
            turn(dot, "Pet，请阅读我刚保存的图片。")
            assert received_images == [data_url]
            assert replies["Pet，请阅读我刚保存的图片。"]["notes"][0]["sourceTitle"] == "实地图像"

            turn(discussion, "普通会话里的笔记请求。")
            assert "pet_inbox" not in offered["普通会话里的笔记请求。"]
            monkeypatch.setattr("forchat.session_stream.load_plugins", lambda _: [])
            turn(dot, "插件未加载时也可以聊天。")
            assert "pet_inbox" not in offered["插件未加载时也可以聊天。"]
        finally:
            server.shutdown()
            thread.join(timeout=2)
            handler.stop_triggers()
