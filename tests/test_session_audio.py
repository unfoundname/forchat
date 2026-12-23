"""A desktop recording survives restart, remains session-scoped, and reaches the worker."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest
from test_session_attachments import _isolated_manager, _request, _serve

from forchat.project_task_input import freeze_task_input
from forchat.providers import tool_chunks
from forchat.session_store import SessionStore


def test_session_recording_reopens_and_hands_off_original(tmp_path, monkeypatch):
    original = (Path(__file__).parent / "fixtures" / "recording-opus.webm").read_bytes()
    encoded = base64.b64encode(original).decode("ascii")
    payload = {"kind": "audio", "media_type": "audio/webm", "name": "讨论录音.webm", "data": encoded}
    audio_id = ""

    def reply(messages):
        if messages[-1]["role"] != "tool":
            content = messages[-1]["content"]
            assert isinstance(content, str)
            assert f"workspace file: attachments/{audio_id}.webm" in content
            assert "no transcript supplied" in content and encoded not in content
            return tool_chunks([("glob", {"path": "attachments", "pattern": "*.webm"})])
        assert audio_id + ".webm" in messages[-1]["content"]
        return tool_chunks([("report", {"verdict": "PASS", "summary": "已收到录音原件。"})])

    manager = _isolated_manager(tmp_path, monkeypatch, reply)
    with _serve(manager) as base:
        with _request(base, "/sessions", {"title": "新会话"}) as response:
            session_id = json.load(response)["id"]
        chat = f"/sessions/{session_id}"
        with _request(base, chat + "/messages", {"attachments": [payload]}) as response:
            message = json.load(response)
        assert message["session_title"] == "录音讨论"
        audio, = message["attachments"]
        audio_id = audio["id"]
        assert audio == {"id": audio_id, "kind": "audio", "name": "讨论录音.webm",
                         "media_type": "audio/webm", "url": chat + "/attachments/" + audio_id}

        for override in ({"media_type": "image/png"}, {"data": "%%%"}, {"data": "bm90IGF1ZGlv"}):
            with pytest.raises(HTTPError) as invalid:
                _request(base, chat + "/messages", {"attachments": [{**payload, **override}]})
            assert invalid.value.code == 400
            invalid.value.close()

    with _serve(manager) as base:
        with _request(base, chat + "/messages") as response:
            assert json.load(response)["messages"][0]["attachments"] == [audio]
        with _request(base, audio["url"]) as response:
            assert response.headers.get_content_type() == "audio/webm"
            assert response.read() == original
        with _request(base, "/sessions", {"title": "其他会话"}) as response:
            other = json.load(response)["id"]
        with pytest.raises(HTTPError) as denied:
            _request(base, f"/sessions/{other}/attachments/{audio_id}")
        assert denied.value.code == 404
        denied.value.close()
        with _request(base, chat + "/reply-stream", {"message_id": message["id"]}) as response:
            frames = [json.loads(line[6:]) for line in response.read().decode().splitlines()
                      if line.startswith("data: ")]
        assert frames[-1]["done"] and frames[-1]["message"]["text"] == "已收到录音原件。"

    seed = tmp_path / "seed"
    freeze_task_input(SessionStore(tmp_path / "sessions"), session_id, message["id"], "整理录音",
                      seed, attachment_ids=[audio_id])
    brief = json.loads((seed / "forchat-input" / message["id"] / "brief.json").read_bytes())
    saved, = brief["attachments"]
    assert (saved["kind"], saved["media_type"], saved["sha256"]) == (
        "audio", "audio/webm", hashlib.sha256(original).hexdigest())
    assert (seed / saved["path"]).read_bytes() == original
