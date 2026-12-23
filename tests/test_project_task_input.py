"""The task receives the confirmed goal and byte-identical conversation originals."""
from __future__ import annotations

import base64
import hashlib
import io
import json

import pytest
from PIL import Image

from forchat.project_task_input import freeze_task_input
from forchat.session_attachments import AttachmentInput, attachment_path
from forchat.session_store import DOT_SESSION, SessionStore
from forchat.session_stream import _input


def _image(media_type="image/png", format="PNG", *, color=(192, 81, 36)):
    buffer = io.BytesIO()
    Image.new("RGB", (32, 24), color).save(buffer, format=format)
    return AttachmentInput("image", "../../封面", buffer.getvalue(), media_type)


def _dot(store):
    return store.create("你的 Dot", DOT_SESSION, "你的 Dot", personal=True)["id"]


def test_recent_attachment_labels_are_private_in_views_model_input_and_brief(tmp_path):
    store = SessionStore(tmp_path / "state")
    sid = _dot(store)
    original = _image()
    private_url = "https://host.invalid/private-account/path%252F设计.png?token=private-query"
    image = AttachmentInput("image", private_url, original.content, original.media_type)
    text = AttachmentInput("text", r"C:\private-account\credentials.json", b"agreed requirements")
    sent = store.add_message(sid, "user", "按这两份附件开工", [image, text])
    original_history = store.get(sid, materialize_messages=False)["messages"]
    assert [a["name"] for a in original_history[0]["attachments"]] == [private_url, text.name]
    messages = store.get(sid)["messages"]
    listed = store.list_sessions(display_names=True)[0]["messages"]
    for message in (sent, messages[0], listed[0]):
        assert [a["name"] for a in message["attachments"]] == ["设计.png", "文本附件"]
    # Even a caller supplying materialized legacy labels gets safe model input.
    legacy = messages[0]
    legacy["attachments"][0]["name"] = private_url
    legacy["attachments"][1]["name"] = text.name
    model_input = _input([legacy], tmp_path / "turn", store, sid)
    seed = tmp_path / "seed"
    freeze_task_input(store, sid, sent["id"], "开工", seed)
    brief = json.loads((seed / "forchat-input" / sent["id"] / "brief.json").read_bytes())
    assert [a["name"] for a in brief["attachments"]] == ["设计.png", "文本附件"]
    assert hashlib.sha256(original.content).hexdigest() == brief["attachments"][0]["sha256"]
    for projection in (model_input, brief, listed):
        visible = json.dumps(projection, ensure_ascii=False)
        assert "private-account" not in visible and "private-query" not in visible
        assert "credentials.json" not in visible


def test_freeze_confirmed_goal_with_same_session_original(tmp_path):
    store = SessionStore(tmp_path / "state")
    session_id = _dot(store)
    image = _image()
    before = store.add_message(session_id, "user", "考虑先做红色。", [image])
    final = store.add_message(session_id, "user", "改成蓝色。")
    image_id = before["attachments"][0]["id"]
    late = store.add_message(session_id, "user", "以后考虑米色。", [_image()])
    seed = tmp_path / "seed"
    goal = "使用先前粘贴的原图，界面改为蓝色。"

    task = freeze_task_input(store, session_id, final["id"], goal, seed, attachment_ids=[image_id])
    manifest = seed / "forchat-input" / final["id"] / "brief.json"
    brief = json.loads(manifest.read_text(encoding="utf-8"))
    entry, = brief["attachments"]
    assert brief["goal"] == goal
    assert task.startswith(goal) and "红色" not in task and "米色" not in task
    assert entry["message_id"] == before["id"]
    raw = store.get(session_id, materialize_messages=False)["messages"][0]["attachments"][0]
    assert raw["name"] == image.name and raw["id"] == image_id
    assert entry["name"] == before["attachments"][0]["name"] == "封面"
    assert entry["sha256"] == hashlib.sha256(image.content).hexdigest()
    assert (seed / entry["path"]).read_bytes() == image.content
    pins = json.loads(task.rsplit("```json\n", 1)[1].removesuffix("\n```"))
    assert pins == [
        {"path": manifest.relative_to(seed).as_posix(), "sha256": hashlib.sha256(manifest.read_bytes()).hexdigest()},
        {"path": entry["path"], "sha256": entry["sha256"]},
    ]
    assert freeze_task_input(store, session_id, final["id"], goal, seed) == task

    other = store.create("Other")
    other_msg = store.add_message(other["id"], "user", "另一会话的图。", [_image()])
    for bad in (late["attachments"][0]["id"], other_msg["attachments"][0]["id"]):
        with pytest.raises(ValueError, match="同一会话"):
            freeze_task_input(store, session_id, final["id"], goal, seed, attachment_ids=[bad])
    with pytest.raises(ValueError, match="本次提交不一致"):
        freeze_task_input(store, session_id, final["id"], "不同的最终要求", seed)
    saved_image = attachment_path(store.root, image_id)
    saved_image.write_bytes(_image(color=(29, 30, 31)).content)
    reopened = SessionStore(store.root)
    another_seed = tmp_path / "untrusted"
    with pytest.raises(ValueError, match="原始会话附件已变化"):
        freeze_task_input(reopened, session_id, final["id"], goal, another_seed, attachment_ids=[image_id])
    assert not another_seed.exists()

    saved_image.write_bytes(image.content)
    recorded = json.loads(store.path.read_text(encoding="utf-8"))
    recorded["sessions"][session_id]["messages"][0]["attachments"][0].pop("sha256")
    store.path.write_text(json.dumps(recorded), encoding="utf-8")
    assert freeze_task_input(SessionStore(store.root), session_id, final["id"], goal, seed) == task


def test_freeze_requires_selected_text_original(tmp_path):
    store = SessionStore(tmp_path / "state")
    session_id = _dot(store)
    message = store.add_message(session_id, "user", "按原附件执行", [
        AttachmentInput("text", "approved.txt", b"approved requirement"),
    ])
    attachment_id = message["attachments"][0]["id"]
    attachment_path(store.root, attachment_id).unlink()
    seed = tmp_path / "seed"

    with pytest.raises(ValueError, match="原始文本附件已不可读取"):
        freeze_task_input(store, session_id, message["id"], "按原附件执行", seed, attachment_ids=[attachment_id])
    assert not seed.exists()
    assert store.remove(session_id)
    with pytest.raises(ValueError, match="找不到交接的会话"):
        freeze_task_input(store, session_id, message["id"], "新要求", seed, attachment_ids=[])
    with pytest.raises(ValueError, match="找不到交接的会话"):
        freeze_task_input(store, session_id, message["id"], "按原附件执行", seed, attachment_ids=[attachment_id],
                          reuse_confirmed_input=True)


def test_dot_presents_originals_to_multimodal_or_text_tools(tmp_path, monkeypatch):
    store = SessionStore(tmp_path / "state")
    session_id = _dot(store)
    jpeg = _image("image/jpeg", "JPEG")
    pasted = store.add_message(session_id, "user", "参考图", [jpeg])
    asset = f"attachments/{pasted['attachments'][0]['id']}.jpg"
    history = store.get(session_id)["messages"]
    seed = tmp_path / "seed"
    monkeypatch.setenv("FORCHAT_VISION", "1")
    content = _input(history, seed, store, session_id)[-1]["content"]
    assert asset in content[0]["text"]
    data = content[1]["image_url"]["url"]
    assert data.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(data.partition(",")[2]) == jpeg.content

    monkeypatch.delenv("FORCHAT_VISION")
    store.add_message(session_id, "user", "按前面的图做，换个颜色。")
    history = store.get(session_id)["messages"]
    messages = _input(history, seed, store, session_id)
    assert asset in messages[0]["content"]
    assert (seed / asset).read_bytes() == jpeg.content


def test_project_history_is_archived_separately_through_the_confirmed_turn(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    project = store.create_project("Project")
    session = store.create("Design", project["id"], project["name"])
    store.add_message(session["id"], "user", "Old direction")
    store.add_message(session["id"], "assistant", "Discussing options")
    final = store.add_message(session["id"], "user", "Confirmed scope")
    store.add_message(session["id"], "user", "Later change")
    seed = tmp_path / "seed"
    task = freeze_task_input(store, session["id"], final["id"], "Confirmed scope", seed)
    manifest = json.loads(next(seed.rglob("brief.json")).read_bytes())
    ref = manifest["source_conversation"]
    raw = (seed / ref["path"]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == ref["sha256"]
    assert [m["text"] for m in json.loads(raw)] == ["Old direction", "Discussing options", "Confirmed scope"]
    assert "Old direction" not in task
