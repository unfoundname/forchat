"""A delayed reply may quote its own history, but cannot overwrite a newer decision."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from test_dot_memory_runtime import _local_server, _post_message, _reply_to

from forchat.memory_store import MemoryStore
from forchat.providers import FakeProvider, tool_chunks
from forchat.server_manager import RunManager
from forchat.session_store import DOT_SESSION, SessionStore
from forchat.tool_bridge import build


@pytest.mark.parametrize("change_during_reply", [False, True])
def test_only_current_user_turn_can_save_memory(tmp_path, change_during_reply):
    session_root = tmp_path / ".sessions"
    SessionStore(session_root).create("Dot", personal=True)
    memories = MemoryStore(session_root)
    original = memories.save("personal", "默认导出", "PDF")
    ready, release = Event(), Event()
    previous, newer = "请记住，以后导出选 PNG。", "撤回 PNG，按原来的 PDF 导出。"

    def respond(messages):
        tail = messages[-1]
        if tail["role"] == "user":
            assert tail["content"] == previous
            ready.set()
            assert release.wait(8)
            return tool_chunks([("memory", {"action": "save", "scope": "personal", "id": original["id"],
                                            "title": "默认导出", "text": "PNG"})])
        assert tail["role"] == "tool"
        return tool_chunks([("report", {"verdict": "PASS", "summary": tail["content"]})])

    manager = RunManager(tmp_path / "runs", tmp_path / "workflows", lambda: FakeProvider(respond),
                         external_tools_factory=build)
    with _local_server(manager) as origin, ThreadPoolExecutor(1) as pool:
        older_id = _post_message(origin, DOT_SESSION, previous)
        if not change_during_reply:
            _post_message(origin, DOT_SESSION, newer)
            release.set()
        reply = pool.submit(_reply_to, origin, DOT_SESSION, older_id)
        try:
            assert ready.wait(8)
            if change_during_reply:
                _post_message(origin, DOT_SESSION, newer)
        finally:
            release.set()
        assert '"saved":true' not in reply.result()["text"].replace(" ", "")
    assert memories.get("personal", original["id"]) == original
