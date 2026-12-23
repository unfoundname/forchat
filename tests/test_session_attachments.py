"""Persist pasted discussion content through the real session HTTP handler."""
from __future__ import annotations

import base64
import io
import json
import threading
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from PIL import Image

from forchat import server
from forchat.providers import FakeProvider, tool_chunks
from forchat.session_store import SessionStore
from forchat.tool_bridge import build


@contextmanager
def _serve(manager):
    with ThreadingHTTPServer(("127.0.0.1", 0), server._make_handler(manager)) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{http.server_port}"
        finally:
            http.shutdown()
            thread.join()


def _request(base, path, payload=None):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = Request(base + path, data=data, headers={"Content-Type": "application/json"})
    return urlopen(request, timeout=5)


def _isolated_manager(tmp_path, monkeypatch, reply):
    storage = tmp_path / "sessions"
    monkeypatch.setattr(server, "SessionStore", lambda path: SessionStore(storage))
    monkeypatch.setenv("FORCHAT_TRIGGERS_PATH", str(tmp_path / "triggers.db"))
    return server.RunManager(
        tmp_path / "runs", tmp_path / "workflows", provider_factory=lambda: FakeProvider(reply),
        external_tools_factory=build,
    )


def test_legacy_discussion_reply_times_are_restored_without_rewriting_history(tmp_path, monkeypatch):
    manager = _isolated_manager(tmp_path, monkeypatch, lambda _: [])
    session_id = "s-fixture"
    root = tmp_path / "sessions"
    root.mkdir()
    tool = {"type": "tool_result", "ts": 105, "worker_id": "assistant", "tool": "read"}
    messages = [
        {"id": "user-1", "role": "user", "text": "读取文件", "created_at": 100},
        {"id": "reply-1", "role": "assistant", "text": "已读", "created_at": 109,
         "events": [tool], "reply_to": "user-1"},
        {"id": "user-2", "role": "user", "text": "你好", "created_at": 110},
        {"id": "reply-2", "role": "assistant", "text": "你好", "created_at": 114},
        {"id": "user-3", "role": "user", "text": "继续", "created_at": 130},
        {"id": "reply-3", "role": "assistant", "text": "好了", "created_at": 290},
        {"id": "user-4", "role": "user", "text": "请回复", "created_at": 310},
        {"id": "reply-4", "role": "assistant", "text": "收到", "created_at": 320,
         "reply_to": "user-4"},
        {"id": "reply-5", "role": "assistant", "text": "已有耗时", "created_at": 321,
         "elapsed_seconds": 30.5},
    ]
    history = root / "sessions.json"
    history.write_text(json.dumps({"sessions": {session_id: {"id": session_id, "messages": messages}}}), encoding="utf-8")
    saved = history.read_bytes()

    def log(number, start, end, elapsed, last_text, *events):
        folder = root / "replies" / session_id / f"interaction-{number:032x}"
        folder.mkdir(parents=True)
        payload = [
            {"type": "workspace_created", "ts": start},
            *events,
            {"type": "assistant_message", "ts": end - 0.1, "text": last_text},
            {"type": "run_finished", "ts": end, "elapsed": elapsed},
        ]
        (folder / "events.jsonl").write_text("\n".join(map(json.dumps, payload)), encoding="utf-8")

    log(1, 103, 108, 4.25, "已读", tool)
    log(2, 101, 102, 0.25, "已读")
    log(3, 311, 315, 3.25, "收到")
    log(4, 316, 319, 2.5, "收到")

    with _serve(manager) as base:
        with _request(base, f"/sessions/{session_id}/messages") as response:
            restored = {item["id"]: item for item in json.load(response)["messages"]}
        assert restored["reply-1"]["elapsed_seconds"] == 4.25
        assert "elapsed_estimated" not in restored["reply-1"]
        assert restored["reply-2"]["elapsed_seconds"] == 4
        assert restored["reply-2"]["elapsed_estimated"] is True
        assert "elapsed_seconds" not in restored["reply-3"]
        assert restored["reply-4"]["elapsed_seconds"] == 10
        assert restored["reply-4"]["elapsed_estimated"] is True
        assert restored["reply-5"]["elapsed_seconds"] == 30.5
        assert "elapsed_estimated" not in restored["reply-5"]
    assert history.read_bytes() == saved


def test_attachments_survive_a_session_server_restart(tmp_path, monkeypatch):
    seen_prompts = []
    monkeypatch.delenv("FORCHAT_VISION", raising=False)

    def reply(messages):
        seen_prompts.append([dict(message) for message in messages])
        return [
            {"choices": [{"delta": {"reasoning_content": "请先核对"}}]},
            {"choices": [{"delta": {"reasoning_content": "附件里的约束。"}}]},
            {"choices": [{"delta": {"content": "已收到"}}]},
            *tool_chunks([("report", {"verdict": "PASS", "summary": "已收到"})]),
        ]

    manager = _isolated_manager(tmp_path, monkeypatch, reply)
    buffer = io.BytesIO()
    Image.new("RGB", (32, 24), (192, 81, 36)).save(buffer, format="PNG")
    png = buffer.getvalue()
    pasted = ("第一段\r\n  第二段\n" * 2000) + "末尾\r"
    image_input = {
        "kind": "image", "name": "剪贴板.png", "media_type": "image/png",
        "data": base64.b64encode(png).decode("ascii"),
    }

    with _serve(manager) as base:
        with _request(base, "/sessions", {"title": "复核附件"}) as response:
            session = json.load(response)
        session_url = f"/sessions/{session['id']}"
        with _request(base, f"{session_url}/messages", {"text": "已有消息"}) as response:
            old_message = json.load(response)
        assert "attachments" not in old_message
        with _request(base, f"{session_url}/messages", {
            "text": "",
            "attachments": [{"kind": "text", "name": "粘贴的文本", "text": pasted}, image_input],
        }) as response:
            assert response.status == 201
            saved = json.load(response)
        assert saved["text"] == ""
        assert saved["attachments"][0]["text"] == pasted
        image = saved["attachments"][1]
        assert set(image) == {"id", "kind", "name", "url"}

        malformed_image = {**image_input, "media_type": "image/jpeg"}
        with pytest.raises(HTTPError) as rejected:
            _request(base, f"{session_url}/messages", {"attachments": [malformed_image]})
        with rejected.value as response:
            assert response.code == 400

        with _request(base, f"{session_url}/reply-stream", {}) as response:
            assert b'"done": true' in response.read()
        content = seen_prompts[0][-1]["content"]
        assert [part["type"] for part in content] == ["text", "image_url"]
        assert pasted in content[0]["text"] and f"workspace file: attachments/{image['id']}.png" in content[0]["text"]
        assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")

    with _serve(manager) as base:
        with _request(base, f"{session_url}/messages") as response:
            messages = json.load(response)["messages"]
        assert messages == [old_message, saved, messages[-1]]
        assert messages[-1]["text"] == "已收到"
        assert messages[-1]["reasoning"] == "请先核对附件里的约束。"
        with _request(base, image["url"]) as response:
            assert response.headers["Content-Type"] == "image/png"
            assert response.headers["X-Content-Type-Options"] == "nosniff"
            assert response.read() == png
        with _request(base, "/sessions", {"title": "另一会话"}) as response:
            other = json.load(response)
        with pytest.raises(HTTPError) as rejected:
            _request(base, f"/sessions/{other['id']}/attachments/{image['id']}")
        with rejected.value as response:
            assert response.code == 404


def test_first_message_names_new_sessions_once(tmp_path, monkeypatch):
    manager = _isolated_manager(tmp_path, monkeypatch, lambda _: [])
    expected = {}
    with _serve(manager) as base:
        for original, message, title in (
            ("新会话", {"text": "整理前端验收。\n多行说明"}, "整理前端验收"),
            ("手动标题", {"text": "请保留原标题"}, "手动标题"),
            ("新会话", {"attachments": [
                {"kind": "text", "name": "粘贴的文本", "text": "首行标题\n第二行"}
            ]}, "首行标题"),
        ):
            with _request(base, "/sessions", {"title": original}) as response:
                session = json.load(response)
            url = f"/sessions/{session['id']}"
            with _request(base, f"{url}/messages", message) as response:
                saved = json.load(response)
            assert saved.get("session_title", original) == title
            with _request(base, f"{url}/messages", {"text": "后续消息"}) as response:
                assert "session_title" not in json.load(response)
            expected[url] = title

    with _serve(manager) as base:
        for url, title in expected.items():
            with _request(base, url) as response:
                assert json.load(response)["title"] == title


def test_session_executes_tools_by_default_and_restores_results(tmp_path, monkeypatch):
    calls = []
    token = "published-token-739"

    def reply(messages):
        calls.append(messages)
        if messages[-1]["role"] != "tool":
            assert messages[-1]["role"] == "user"
            return [
                {"choices": [{"delta": {"reasoning_content": "需要读取附件。"}}]},
                {"choices": [{"delta": {"content": "我先找一下附件。"}}]},
                *tool_chunks([("unavailable_test_tool", {}), ("read", {"path": "attachments/1.txt"})]),
            ]
        assert token in messages[-1]["content"]
        assert messages[-3]["reasoning_content"] == "需要读取附件。"
        return tool_chunks([("report", {"verdict": "PASS", "summary": f"已找到 {token}。"})])

    manager = _isolated_manager(tmp_path, monkeypatch, reply)
    with _serve(manager) as base:
        with _request(base, "/sessions", {"title": "读附件"}) as response:
            session = json.load(response)
        root = f"/sessions/{session['id']}"
        with _request(base, f"{root}/messages", {
            "text": "请用工具读取附件",
            "attachments": [{"kind": "text", "name": "验收文本", "text": token}],
        }) as response:
            source = json.load(response)
        with _request(base, f"{root}/reply-stream", {"message_id": source["id"]}) as response:
            frames = [json.loads(line[6:]) for line in response.read().decode().splitlines()
                      if line.startswith("data: ")]
        assert len(calls) == 2
        assert frames[-1]["done"] is True
        saved = frames[-1]["message"]
        assert saved["text"] == f"已找到 {token}。"
        assert saved["reasoning"] == "需要读取附件。"
        assert [frame["event"] for frame in frames if "event" in frame] == saved["events"]
        assert [event["type"] for event in saved["events"]] == [
            "assistant_message", "tool_call", "tool_rejected", "tool_call", "tool_result",
        ]
        progress, rejected_call, rejection, call, result = saved["events"]
        assert progress["text"] == "我先找一下附件。"
        assert progress["ts"] <= rejected_call["ts"] <= rejection["ts"] <= call["ts"] <= result["ts"]
        assert call["tool"] == result["tool"] == "read"
        assert rejection["tool"] == rejected_call["tool"] == "unavailable_test_tool"
        assert rejection["reason"] == "not_in_whitelist"
        assert saved["elapsed_seconds"] >= 0
        with _request(base, f"{root}/reply-stream", {"message_id": source["id"]}) as response:
            frames_replayed = [json.loads(line[6:]) for line in response.read().decode().splitlines()
                               if line.startswith("data: ")]
        assert frames_replayed == [frames[-1]]
        assert len(calls) == 2
    with _serve(manager) as base:
        with _request(base, f"{root}/messages") as response:
            messages = json.load(response)["messages"]
        assert messages[-1] == saved
        with _request(base, f"{root}") as response:
            assert json.load(response)["run_ids"] == []


def test_discussion_access_is_saved_per_session_and_bound_to_a_message(tmp_path, monkeypatch):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside-session-workspace", encoding="utf-8")

    def reply(messages):
        if messages[-1]["role"] != "tool":
            return tool_chunks([("read", {"path": str(outside)})])
        observed = messages[-1]["content"]
        summary = "host-file" if "outside-session-workspace" in observed else "workspace-denied"
        return tool_chunks([("report", {"verdict": "PASS", "summary": summary})])

    manager = _isolated_manager(tmp_path, monkeypatch, reply)
    with _serve(manager) as base:
        with _request(base, "/sessions", {"title": "权限验收"}) as response:
            session = json.load(response)
            assert session["access_mode"] == "workspace"
        url = f"/sessions/{session['id']}"
        with _request(base, url + "/messages", {"text": "检查工作区"}) as response:
            isolated = json.load(response)
            assert isolated["access_mode"] == "workspace"

        request = Request(base + url + "/access", b'{"access_mode":"full"}',
                          headers={"Content-Type": "application/json", "Origin": "https://external.invalid"})
        with pytest.raises(HTTPError) as rejected:
            urlopen(request, timeout=5)
        assert rejected.value.code == 403
        with closing(HTTPConnection(base.removeprefix("http://"), timeout=1)) as connection:
            connection.putrequest("POST", url + "/access")
            connection.putheader("Origin", "https://external.invalid")
            connection.putheader("Content-Length", "1")
            connection.endheaders()
            with connection.getresponse() as refused:
                assert refused.status == 403 and refused.getheader("Connection") == "close"
                assert json.load(refused) == {"error": "跨站请求不能修改会话"}
        with _request(base, url) as response:
            assert json.load(response)["access_mode"] == "workspace"

        with _request(base, url + "/access", {"access_mode": "full"}) as response:
            assert json.load(response) == {"access_mode": "full"}
        with _request(base, url + "/reply-stream", {"message_id": isolated["id"]}) as response:
            assert b'"text": "workspace-denied"' in response.read()

        with pytest.raises(HTTPError) as stale:
            _request(base, url + "/messages", {"text": "权限不匹配", "access_mode": "workspace"})
        assert stale.value.code == 409
        with _request(base, url + "/messages", {"text": "检查主机", "access_mode": "full"}) as response:
            granted = json.load(response)
        with _request(base, url + "/reply-stream", {"message_id": granted["id"]}) as response:
            assert b'"text": "host-file"' in response.read()
        with _request(base, "/sessions", {"title": "独立会话"}) as response:
            assert json.load(response)["access_mode"] == "workspace"

    with _serve(manager) as base:
        with _request(base, url) as response:
            assert json.load(response)["access_mode"] == "full"
