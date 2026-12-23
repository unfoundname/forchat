"""Drafts derive from a saved user turn without starting a run."""
from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from forchat.project_task_draft import project_task_draft
from forchat.project_tasks import ProjectTasks
from forchat.secrets_runtime import secret_scope
from forchat.server import _make_handler
from forchat.server_manager import RunManager
from forchat.session_attachments import AttachmentInput
from forchat.session_store import DOT_SESSION, SessionStore
from test_project_task_input import _image


def _provider(result, inspect):
    def stream(model, messages, tools):
        assert tools is None
        inspect(json.loads(messages[-1]["content"]))
        yield {"choices": [{"delta": {"content": json.dumps(result, ensure_ascii=False)}}]}

    return SimpleNamespace(stream=stream, default_model="fake")


def _new_turn(store, project, text, attachments=None):
    session = store.create("项目讨论", project["id"], project["name"])
    turn = store.add_message(session["id"], "user", text, attachments)
    return session["id"], turn


def test_http_drafts_saved_conversation_but_does_not_start_run(tmp_path):
    seen = []
    reply = {"status": "ready", "title": "调整登录页面", "requirements": "将登录页主题改为蓝色",
             "acceptance": "打开登录页，核对主题为蓝色", "attachmentIds": []}
    manager = RunManager(tmp_path / "runs", tmp_path, lambda: _provider(reply, seen.append))
    store = SessionStore(tmp_path / ".sessions")
    project = store.create_project("通讯项目")
    other = store.create_project("另一个项目")
    other_session, other_turn = _new_turn(store, other, "另一项目的工作")
    store.create("Dot", personal=True, workflow_id="heavy")
    old = store.add_message(DOT_SESSION, "user", "把登录页面做成红色", [_image()])
    original = _image()
    latest = store.add_message(DOT_SESSION, "user", "撤销红色方案，登录页改为蓝色。参照本图。", [original])
    store.add_message(DOT_SESSION, "assistant", "无关的回复", reply_to=old["id"])
    coherent = store.add_message(DOT_SESSION, "assistant", "理解，保留原来的登录行为。", reply_to=latest["id"])
    asset_id = latest["attachments"][0]["id"]
    reply["attachmentIds"] = [asset_id]
    handler = _make_handler(manager)

    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/projects/{project['id']}/task-draft"
        payload = {"sessionId": DOT_SESSION, "messageId": latest["id"], "baseRunId": None}

        def draft(body, headers=None):
            request = Request(url, data=json.dumps(body).encode("utf-8"),
                              headers={"Content-Type": "application/json", **(headers or {})})
            with urlopen(request, timeout=5) as response:
                assert response.status == 200
                return json.load(response)

        try:
            with pytest.raises(HTTPError) as blocked:
                draft(payload, {"Origin": "https://example.invalid"})
            assert blocked.value.code == 403
            with pytest.raises(HTTPError) as wrong_project:
                draft({**payload, "sessionId": other_session, "messageId": other_turn["id"]})
            assert wrong_project.value.code == 404
            with pytest.raises(HTTPError) as stale:
                draft({**payload, "messageId": old["id"]})
            assert stale.value.code == 400
            assert not seen

            assert draft(payload) == {"status": "ready", "title": reply["title"],
                                     "requirements": reply["requirements"], "acceptance": reply["acceptance"],
                                     "workflow": {"id": "heavy", "name": "Heavy · 重型项目开发"},
                                     "source": {"sessionId": DOT_SESSION, "messageId": latest["id"],
                                                "attachmentIds": [asset_id]}}
            data, = seen
            assert data["latestUserMessageId"] == latest["id"]
            assert [row["id"] for row in data["conversation"]] == [old["id"], latest["id"], coherent["id"]]
            assert [row["id"] for row in data["attachments"]] == [old["attachments"][0]["id"], asset_id]
            assert all(set(row) == {"id", "messageId", "kind", "name"} for row in data["attachments"])
            assert manager.list_runs() == []
            assert store.get(DOT_SESSION)["run_ids"] == []
            assert store.get_media(DOT_SESSION, asset_id)[1] == original.content
        finally:
            server.shutdown()
            thread.join(timeout=3)
            handler.stop_triggers()


def test_text_attachment_preview_is_bounded_and_does_not_treat_greeting_as_task(tmp_path):
    store = SessionStore(tmp_path)
    project = store.create_project("通讯项目")
    response = {"status": "needs_input", "question": "你想先修复哪条通知？"}
    seen = []
    tasks = ProjectTasks(SimpleNamespace(provider_factory=lambda: _provider(response, seen.append)), store)
    session, greeting = _new_turn(store, project, "你好！")

    def draft(turn):
        return project_task_draft(tasks, project["id"], {"sessionId": session, "messageId": turn["id"], "baseRunId": None})

    assert draft(greeting)["status"] == "needs_input"
    assert not seen

    content = "修复断开连接后通知没有出现的问题。 private-token-123 " + "需求" * 8000
    pasted = store.add_message(session, "user", "你好！", [AttachmentInput("text", "需求.txt", content.encode("utf-8"))])
    with secret_scope({"TOKEN": "private-token-123"}):
        assert draft(pasted) == {**response, "workflow": {"id": "project-maintenance", "name": "项目持续更新"}}
    attachment, = seen[0]["attachments"]
    assert attachment["id"] == pasted["attachments"][0]["id"]
    assert attachment["text"].startswith("修复断开连接后通知没有出现的问题。 «redacted»")
    assert len(attachment["text"]) < len(content)
    assert attachment["textTruncated"] is True
    assert store.get(session)["messages"][-1]["attachments"][0]["text"] == content


def test_confirming_working_directory_does_not_select_an_accepted_snapshot(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    project = store.create_project("已绑定项目")
    session, message = _new_turn(store, project, "请调整搜索布局")
    payload = {"sessionId": session, "messageId": message["id"], "baseRunId": None, "baseMode": "working-directory"}
    response = {"status": "ready", "title": "搜索布局", "requirements": "调整搜索布局",
                "acceptance": "检查搜索表单", "attachmentIds": []}
    seen = []
    manager = RunManager(tmp_path / "runs", tmp_path, lambda: _provider(response, seen.append))
    tasks = ProjectTasks(manager, store)
    with pytest.raises(ValueError, match="关联工作目录"):
        project_task_draft(tasks, project["id"], payload)
    source = tmp_path / "workspace"
    source.mkdir()
    tasks.bind(project["id"], str(source))
    with pytest.raises(ValueError, match="历史版本"):
        project_task_draft(tasks, project["id"], {**payload, "baseRunId": "historical"})
    result = project_task_draft(tasks, project["id"], payload)
    assert result["baseMode"] == "working-directory" and result["baseDirectory"] == str(source)
    assert seen[0]["baseRunId"] is None and seen[0]["baseMode"] == "working-directory"


def test_rejects_unrelated_attachment_in_draft_and_new_messages_during_draft(tmp_path):
    store = SessionStore(tmp_path)
    project = store.create_project("通讯项目")
    session, message = _new_turn(store, project, "请把按钮改成蓝色")
    payload = {"sessionId": session, "messageId": message["id"], "baseRunId": None}
    ready = {"status": "ready", "title": "更换颜色", "requirements": "按钮颜色用蓝色",
             "acceptance": "打开网页，确认按钮为蓝色", "attachmentIds": ["a-" + "e" * 32]}
    manager = SimpleNamespace(provider_factory=lambda: _provider(ready, lambda _: None))
    tasks = ProjectTasks(manager, store)
    with pytest.raises(RuntimeError, match="无法从会话生成任务草稿"):
        project_task_draft(tasks, project["id"], payload)

    def new_user_message(_):
        store.add_message(session, "user", "先别改颜色")

    ready["attachmentIds"] = []
    manager.provider_factory = lambda: _provider(ready, new_user_message)
    with pytest.raises(ValueError, match="已有新消息"):
        project_task_draft(tasks, project["id"], payload)


def test_long_conversation_recovers_named_original_without_sending_old_turns(tmp_path):
    store = SessionStore(tmp_path)
    project = store.create_project("阅读器")
    raw = _image()

    def upload(label):
        return AttachmentInput("image", label + ".png", raw.content, "image/png")

    session, first = _new_turn(store, project, "旧版朱红", [upload("青岚折页原稿"), upload("旧图"), upload("保密设想")])
    _, foreign = _new_turn(store, project, "另一个会话", [upload("青岚折页原稿")])
    chosen, revoked, ignored = [item["id"] for item in first["attachments"]]
    for index in range(65):
        store.add_message(session, "assistant", f"其他讨论 {index}")
    anchor = store.add_message(session, "user", "采用青岚折页原稿。不要用旧图。将书签改成海军蓝。")
    payload = {"sessionId": session, "messageId": anchor["id"], "baseRunId": None}
    record = {"status": "ready", "title": "书签", "requirements": "改为海军蓝", "acceptance": "核对书签颜色",
              "attachmentIds": [chosen], "excludedOriginals": [{"id": revoked, "quote": "不要用旧图。"}]}
    seen = []
    manager = SimpleNamespace(provider_factory=lambda: _provider(record, seen.append))
    tasks = ProjectTasks(manager, store)
    draft = project_task_draft(tasks, project["id"], payload)
    assert draft["source"]["attachmentIds"] == [chosen]
    assert draft["excludedOriginals"] == [{"id": revoked, "name": "旧图.png", "quote": "不要用旧图。"}]
    data, = seen
    assert data["historyTruncated"]
    assert set(data["historicalReferences"]) == {chosen, revoked}
    assert {row["id"] for row in data["attachments"]} == {chosen, revoked}
    assert first["id"] not in {row["id"] for row in data["conversation"]}
    shared = json.dumps(data, ensure_ascii=False)
    assert all(value not in shared for value in ("旧版朱红", ignored, foreign["attachments"][0]["id"]))
    record["excludedOriginals"][0]["quote"] = "旧图"
    assert project_task_draft(tasks, project["id"], payload)["status"] == "needs_input"
    record["excludedOriginals"][0]["quote"] = "不要用旧图。"
    record["attachmentIds"] = []
    assert project_task_draft(tasks, project["id"], payload)["status"] == "needs_input"
    del record["excludedOriginals"]
    record["attachmentIds"] = [chosen]
    assert project_task_draft(tasks, project["id"], payload)["status"] == "needs_input"

    store.add_message(session, "user", "同名的另一份", [upload("青岚折页原稿")])
    anchor = store.add_message(session, "user", "把青岚折页原稿交给实现。")
    manager.provider_factory = lambda: pytest.fail("先澄清同名原件")
    assert project_task_draft(tasks, project["id"], {**payload, "messageId": anchor["id"]})["status"] == "needs_input"
