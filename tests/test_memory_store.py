"""Saved Markdown belongs to the profile and keeps scopes separate."""
from __future__ import annotations

import json
import os
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import pytest
from test_server import _manager

from forchat.memory_store import MemoryStore, MemoryUnavailable, project_scope
from forchat.server import _make_handler
from forchat.session_store import SessionStore


def test_markdown_memory_survives_removed_conversation_and_keeps_scope(tmp_path):
    profile = tmp_path / ".sessions"
    sessions = SessionStore(profile)
    session = sessions.create("临时会话")
    store = MemoryStore(profile)
    note = store.save("personal", "答复偏好", "**记录选择**，给出可核对的结果。")
    project = project_scope("personal")
    decision = store.save(project, "项目决定", "与个人记录分开。")
    another_case = project_scope("Personal")
    store.save(another_case, "其他项目", "各自保留。")
    sessions.remove(session["id"])
    reopened = MemoryStore(SessionStore(profile).root)
    assert reopened.enabled() and reopened.get("personal", note["id"]) == note
    assert reopened.list(project, query="分开") == [decision]
    assert reopened.list(another_case, query="分开") == []
    assert reopened.list("personal") == [note]
    index = reopened.index("personal")
    assert f"[答复偏好]({note['id']}.md)" in index and note["text"] not in index
    disk = next((profile / "memory" / "personal").glob("*.md"))
    assert disk.read_text(encoding="utf-8").endswith("\n\n" + note["text"])

    assert reopened.set_enabled(False) is False and not MemoryStore(profile).enabled()
    edit = reopened.save("personal", "新版偏好", "分段、简洁。", id=note["id"])
    assert edit["createdAt"] == note["createdAt"] and edit["id"] == note["id"]
    assert reopened.forget("personal", note["id"])
    assert not reopened.forget("personal", note["id"])
    assert reopened.index("personal") == "" and reopened.list(project) == [decision]


def test_memory_rejects_unsafe_paths_and_credential_content(tmp_path):
    store = MemoryStore(tmp_path)
    with pytest.raises(ValueError, match="记忆范围"):
        store.save("project:../outside", "标题", "内容")
    with pytest.raises(ValueError, match="包含凭据"):
        store.save("personal", "凭据", "-----BEGIN OPENSSH PRIVATE KEY-----")
    with pytest.raises(ValueError, match="包含凭据"):
        store.save("personal", "偏好", "API key: sk-synthetic-test-key")
    good = store.save("personal", "日常格式", "代码风格使用两个空格，凭据通过系统管理。")
    with pytest.raises(ValueError, match="记忆编号"):
        store.get("personal", "../../private")
    with pytest.raises(LookupError):
        store.save("personal", "标题", "内容", id="a" * 32)
    local_file = next((tmp_path / "memory" / "personal").glob("*.md"))
    os.link(local_file, tmp_path / "outside.md")
    assert not store.list("personal")
    with pytest.raises(MemoryUnavailable):
        store.get("personal", good["id"])
    with pytest.raises(MemoryUnavailable):
        store.forget("personal", good["id"])


def test_memory_http_only_owner_can_manage_explicit_scopes(tmp_path):
    manager = _manager(tmp_path)
    SessionStore(tmp_path / ".sessions").ensure_projects([{"id": "personal", "name": "项目甲"}])
    with ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}/memory"
        project = "/" + quote(project_scope("personal"), safe="")

        def call(path="", payload=None, **headers):
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
            request = Request(base + path, data=data, headers={"Content-Type": "application/json", **headers})
            with urlopen(request, timeout=5) as response:
                return response.status, json.load(response)

        def denies(status, path, payload=None, **headers):
            with pytest.raises(HTTPError) as failure:
                call(path, payload, **headers)
            with failure.value as response:
                assert response.code == status
                assert json.load(response)["error"]

        try:
            assert {"scope": "project:personal", "name": "项目甲"} in call()[1]["scopes"]
            note = {"title": "项目决定", "text": "固定这个验收口径。"}
            denies(403, project, note, Origin="https://outside.invalid")
            denies(403, "/personal", Origin="chrome-extension://example")
            denies(404, "/project%3Aunknown")
            assert call(project)[1]["entries"] == []
            status, created = call(project, note)
            assert status == 201 and call("/personal")[1]["entries"] == []
            assert call(project + "?q=%E9%AA%8C%E6%94%B6&limit=1")[1]["entries"] == [created]
            assert call("", {"enabled": False})[1] == {"enabled": False}
            assert call(project)[1]["entries"] == [created]
            assert call(project + "/forget", {"id": created["id"]})[1] == {"forgotten": True}
            assert call(project)[1]["entries"] == []
        finally:
            server.shutdown()
            thread.join(timeout=5)
