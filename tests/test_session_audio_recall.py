"""Voice-only messages can be recalled without exposing the recording or its private path."""

import pytest

from forchat.session_recall import read_history, search_history


def test_recall_audio_message_finds_safe_metadata_only():
    attachment_id = "a-" + "1" * 32
    item = {"id": attachment_id, "kind": "audio", "name": r"C:\private-user\会议.wav",
            "url": "/private-url", "data": "private-recording-bytes"}
    message = {"id": "m-000000000001", "role": "user", "text": "", "attachments": [item]}
    history = [message, {**message, "id": "internal", "session_context": True}]
    for query in ("录音", "音频", "audio", "会议.wav"):
        assert search_history(history, query, 0)["entries"] == [
            {"id": message["id"], "role": "user", "excerpt": "录音附件 · 会议.wav"}
        ]
    assert search_history(history, "private", 0)["entries"] == []
    assert read_history(history, message["id"], 0)["attachments"] == [
        {"id": attachment_id, "kind": "audio", "name": "会议.wav"}
    ]
    with pytest.raises(ValueError, match="没有这条消息"):
        read_history(history, "internal", 0)
