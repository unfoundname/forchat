"""Persistent memory is scoped to the active conversation and outlives its transcript."""
from __future__ import annotations

import base64
import json
import re
import threading
from contextlib import contextmanager
from hashlib import sha256
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen

from test_project_task_input import _image
from test_project_tasks import _report, _wait

from forchat.memory_store import MemoryStore, project_scope
from forchat.project_tasks import ProjectTasks
from forchat.providers import FakeProvider, tool_chunks
from forchat.run_skills import read_skill_snapshot
from forchat.server import _make_handler
from forchat.server_manager import RunManager
from forchat.session_store import DOT_SESSION, SessionStore
from forchat.tool_bridge import build
from forchat.tools.memory import bind_session_memory


@contextmanager
def _local_server(manager):
    handler = _make_handler(manager)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()
            thread.join(timeout=2)
            handler.stop_triggers()


def _post_message(origin: str, session_id: str, text: str) -> str:
    path = f"{origin}/sessions/{session_id}"
    with urlopen(Request(path + "/messages", data=json.dumps(
        {"role": "user", "text": text}).encode("utf-8")), timeout=10) as response:
        return json.load(response)["id"]


def _reply(origin: str, session_id: str, text: str) -> dict:
    return _reply_to(origin, session_id, _post_message(origin, session_id, text))


def _reply_to(origin: str, session_id: str, message_id: str) -> dict:
    path = f"{origin}/sessions/{session_id}"
    with urlopen(Request(path + "/reply-stream", data=json.dumps(
        {"message_id": message_id}).encode("utf-8")), timeout=12) as response:
        frames = [json.loads(line[6:]) for line in response.read().decode("utf-8").splitlines()
                  if line.startswith("data: ")]
    assert frames[-1].get("done") is True, frames
    return frames[-1]["message"]


def test_dot_mounts_grilling_in_the_first_reply_only_for_personal_dot(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_SKILLS", str(tmp_path / "custom-skills"))
    profile = tmp_path / ".sessions"
    sessions = SessionStore(profile)
    sessions.create("Dot", personal=True)
    chat_id = sessions.create("普通会话")["id"]
    prompts = []

    def respond(messages):
        prompts.append(messages[0]["content"])
        return tool_chunks([("report", {"verdict": "PASS", "summary": "收到。"})])

    manager = RunManager(tmp_path / "runs", tmp_path / "workflows",
                         lambda: FakeProvider(respond), external_tools_factory=build)
    with _local_server(manager) as origin:
        _reply(origin, DOT_SESSION, "帮我做一个项目管理工具。")
        _reply(origin, chat_id, "帮我做一个项目管理工具。")

    assert len(prompts) == 2
    assert "## 技能：grilling" in prompts[0]
    assert "不同答案会改变必交结果" in prompts[0]
    assert "## 技能：grilling" not in prompts[1]
    dot_run, = (profile / "replies" / DOT_SESSION).glob("interaction-*")
    chat_run, = (profile / "replies" / chat_id).glob("interaction-*")
    assert set(read_skill_snapshot(dot_run)) == {"grilling"}
    assert read_skill_snapshot(chat_run) == {}


def test_dot_memory_reopens_without_the_original_chat(tmp_path):
    profile = tmp_path / ".sessions"
    sessions = SessionStore(profile)
    sessions.create("Dot", personal=True)
    save_request = "请记住我的回复偏好。"
    read_request = "我以前定下的回复风格是什么？"
    remembered = "回复要先说结论。"
    observed = {}

    class RememberingProvider(FakeProvider):
        def stream(self, model, messages, tools=None):
            latest = next(message["content"] for message in reversed(messages) if message["role"] == "user")
            if messages[-1]["role"] == "user":
                function = next(tool["function"] for tool in tools or [] if tool["function"]["name"] == "memory")
                observed[latest] = function
            return super().stream(model, messages, tools)

    def respond(messages):
        tail = messages[-1]
        if tail["role"] == "user" and tail["content"] == save_request:
            assert "save" in observed[save_request]["parameters"]["properties"]["action"]["enum"]
            return tool_chunks([("memory", {"action": "save", "title": "回复风格", "text": remembered})])
        if tail["role"] == "user" and tail["content"] == read_request:
            description = observed[read_request]["description"]
            assert "回复风格" not in description and remembered not in description
            assert "save" not in observed[read_request]["parameters"]["properties"]["action"]["enum"]
            assert save_request not in str(messages), "historical turn survived deletion"
            return tool_chunks([("memory", {"action": "index"})])
        assert tail["role"] == "tool"
        result = json.loads(tail["content"])
        if "index" in result:
            assert "回复风格" in result["index"] and remembered not in result["index"]
            identity = re.search(r"\(([0-9a-f]{32})\.md\)", result["index"]).group(1)
            return tool_chunks([("memory", {"action": "read", "id": identity})])
        answer = "已保存。" if result.get("saved") else result["text"]
        return tool_chunks([("report", {"verdict": "PASS", "summary": answer})])

    manager = RunManager(tmp_path / "runs", tmp_path / "workflows",
                         lambda: RememberingProvider(respond), external_tools_factory=build)
    with _local_server(manager) as origin:
        assert _reply(origin, DOT_SESSION, save_request)["text"] == "已保存。"
    removed = SessionStore(profile)
    assert removed.remove(DOT_SESSION)
    removed.create("Dot", personal=True)
    assert removed.get(DOT_SESSION)["messages"] == []
    assert MemoryStore(profile).list("personal")[0]["text"] == remembered
    with _local_server(manager) as origin:
        assert _reply(origin, DOT_SESSION, read_request)["text"] == remembered


def test_memory_scope_and_project_docs_respect_bound_permissions(tmp_path):
    profile = tmp_path / ".sessions"
    sessions = SessionStore(profile)
    dot = sessions.create("Dot", personal=True)
    alpha = sessions.create_project("Alpha")
    beta = sessions.create_project("Beta")
    alpha_scope, beta_scope = project_scope(alpha["id"]), project_scope(beta["id"])
    chat = sessions.create("Alpha 讨论", project_id=alpha["id"], project_name="Alpha")
    root = tmp_path / "source"
    root.mkdir()
    docs = root / "docs"
    docs.mkdir()
    (root / "AGENTS.md").write_text("[测试入口](docs/testing.md)", encoding="utf-8")
    (docs / "testing.md").write_text("测试先确认回执。", encoding="utf-8")
    manager = RunManager(tmp_path / "runs", tmp_path / "workflows", lambda: FakeProvider())
    tasks = ProjectTasks(manager, sessions)
    tasks.bind(alpha["id"], str(root))
    store = MemoryStore(profile)
    beta_note = store.save(beta_scope, "Beta 决定", "Beta 的独立信息")
    offered = bind_session_memory(profile, chat, sessions.list_projects(), "最终决定保存测试结论。",
                                  project_tasks=tasks)
    _, tool = offered["memory"]
    assert "无权访问" in tool(json.dumps({"action": "read", "scope": beta_scope, "id": beta_note["id"]}))
    assert json.loads(tool('{"action":"project_docs"}'))["entrypoints"] == ["AGENTS.md"]
    assert json.loads(tool('{"action":"read_doc","path":"AGENTS.md"}'))["text"] == "[测试入口](docs/testing.md)"
    assert json.loads(tool('{"action":"read_doc","path":"docs/testing.md"}'))["text"] == "测试先确认回执。"
    assert "没有找到" in tool('{"action":"read_doc","path":"../outside.md"}')
    assert json.loads(tool('{"action":"save","title":"约定","text":"先核对验收回执。"}'))["scope"] == alpha_scope
    assert "凭据" in tool('{"action":"save","title":"配置","text":"API_KEY=temporary-fixture-token"}')
    assert len(store.list(alpha_scope)) == 1
    dot_spec, dot_tool = bind_session_memory(profile, dot, sessions.list_projects(), "请记住项目Alpha的决定")["memory"]
    assert "约定" not in dot_spec["function"]["description"]
    assert "先核对验收回执" not in dot_spec["function"]["description"]
    assert "Beta 决定" not in dot_spec["function"]["description"]
    scope_status = json.loads(dot_tool('{"action":"scopes"}'))
    assert scope_status["defaultReadScope"] == scope_status["writeScope"] == alpha_scope
    index = json.loads(dot_tool('{"action":"index"}'))["index"]
    assert "约定" in index and "Beta 决定" not in index
    assert "没有这个分区" in dot_tool('{"action":"save","title":"无权限","text":"不要写入个人分区。"}')
    assert json.loads(dot_tool(json.dumps({"action": "save", "scope": alpha_scope, "title": "约定", "text": "更新验收条款。"})))["saved"]
    next_spec, _ = bind_session_memory(profile, dot, sessions.list_projects(), "请记住项目Beta的决定")["memory"]
    assert next_spec == dot_spec
    assert len(store.list(alpha_scope)) == 1
    store.set_enabled(False)
    assert bind_session_memory(profile, chat, sessions.list_projects(), "记住测试规则。") == {}
    assert "已暂停记忆" in tool('{"action":"index"}')


def test_dot_reads_original_turn_outside_context_after_reopen(tmp_path):
    sessions = SessionStore(tmp_path / ".sessions")
    sessions.create("Dot", personal=True)
    other_chat = sessions.create("另一个会话")["id"]
    keyword = "蓝杉"
    original = "蓝杉的验收依据是两端离线后恢复同一条消息。"
    private = "另一个会话有自己的蓝杉约定。"
    future = "下一轮才决定蓝杉的发布日期。"
    question = "之前关于蓝杉的验收依据，原话是什么？"
    steps = []

    def respond(messages):
        tail = messages[-1]
        if tail["role"] == "user":
            assert tail["content"] == question
            assert all(text not in str(messages) for text in (original, private, future))
            steps.append("search")
            return tool_chunks([("memory", {"action": "search_history", "query": keyword})])
        assert tail["role"] == "tool" and private not in tail["content"]
        if steps[-1] == "search":
            matches = json.loads(tail["content"])["entries"]
            assert [item["id"] for item in matches] == [source_id]
            assert matches[0]["role"] == "user" and keyword in matches[0]["excerpt"]
            steps.append("read")
            return tool_chunks([("memory", {"action": "read_history", "id": matches[0]["id"]})])
        if steps[-1] == "read":
            result = json.loads(tail["content"])
            assert result["id"] == source_id and result["text"] == original
            steps.append("foreign")
            return tool_chunks([("memory", {"action": "read_history", "id": other_id})])
        assert steps[-1] == "foreign"
        assert "没有这条消息" in tail["content"]
        steps.append("done")
        return tool_chunks([("report", {"verdict": "PASS", "summary": original})])

    manager = RunManager(tmp_path / "runs", tmp_path / "workflows",
                         lambda: FakeProvider(respond), external_tools_factory=build)
    with _local_server(manager) as origin:
        source_id = _post_message(origin, DOT_SESSION, original)
        other_id = _post_message(origin, other_chat, private)
        for number in range(42):
            _post_message(origin, DOT_SESSION, f"第 {number + 1} 次常规更新。")
        question_id = _post_message(origin, DOT_SESSION, question)
        _post_message(origin, DOT_SESSION, future)
    with _local_server(manager) as reopened:
        assert _reply_to(reopened, DOT_SESSION, question_id)["text"] == original
    assert steps == ["search", "read", "foreign", "done"]


def test_memory_reads_long_history_by_returned_offsets(tmp_path):
    profile = tmp_path / ".sessions"
    sessions = SessionStore(profile)
    dot = sessions.create("Dot", personal=True)
    text = "@@" * 2100 + "交付要求🌿" * 900 + "末页验收"
    message = sessions.add_message(DOT_SESSION, "user", text)
    tool = bind_session_memory(profile, dot, sessions.list_projects(), "找出验收要求",
                               history=[message])["memory"][1]
    args = {"action": "read_history", "id": message["id"]}
    from forchat.text import TOOL_RESULT_CONTEXT_CHARS, clip_text

    def model_page(arguments):
        raw = tool(json.dumps(arguments))
        return json.loads(clip_text(raw, TOOL_RESULT_CONTEXT_CHARS))

    page = model_page(args)
    pieces = [page["text"]]
    offset = page["next_offset"]
    assert offset is not None
    while offset is not None:
        page = model_page({**args, "offset": offset})
        pieces.append(page["text"])
        next_offset = page["next_offset"]
        assert next_offset is None or next_offset > offset
        offset = next_offset
    assert "".join(pieces) == text


def test_recalled_attachment_metadata_discloses_only_safe_identifiers_and_names(tmp_path):
    profile = tmp_path / ".sessions"
    sessions = SessionStore(profile)
    dot = sessions.create("Dot", personal=True)
    names = [r"C:\private-owner\catalog\草图.png", "/home/private-owner/credentials.json",
             "https://example.invalid/private-owner/map.png?password=private-owner",
             "data:image/png;base64,private-owner", "sk-gitfixturekey123456", "normal.txt"]
    items = [{"id": f"a-{i:032x}", "kind": "text" if i == 5 else "image", "name": name,
              "url": "/private-owner/attachment", "text": "private-owner",
              "data": "private-owner", "sha256": "private-owner"} for i, name in enumerate(names)]
    history = [{"id": "m-000000000001", "role": "user", "text": "", "attachments": items}]
    tool = bind_session_memory(profile, dot, sessions.list_projects(), "之前的附件", history=history)["memory"][1]
    result = tool(json.dumps({"action": "read_history", "id": history[0]["id"]}))
    assert "private-owner" not in result and "sk-gitfixture" not in result
    metadata = json.loads(result)["attachments"]
    assert [set(item) for item in metadata] == [{"id", "kind", "name"}] * len(items)
    assert [item["name"] for item in metadata] == ["草图.png", "图片附件", "map.png", "图片附件", "图片附件", "normal.txt"]
    hidden_name = json.loads(tool(json.dumps({"action": "search_history", "query": "private-owner"})))
    assert hidden_name["entries"] == []


def test_history_search_paginates_visible_transcript_and_redacts_credentials(tmp_path):
    profile = tmp_path / ".sessions"
    sessions = SessionStore(profile)
    term = "归档"
    dot = sessions.create("Dot", personal=True, context_text="归档的宿主上下文")
    hidden = sessions.add_message(DOT_SESSION, "system", "归档的系统信息")
    token = "test-only-password"
    credential = sessions.add_message(DOT_SESSION, "user", f"归档用 password={token}")
    sessions.add_message(DOT_SESSION, "assistant", "工具执行完成。", reasoning="归档的内部思考",
                         events=[{"type": "tool_result", "result": "归档的工具输出"}])
    visible = [sessions.add_message(DOT_SESSION, "user", f"归档第 {n} 次变更")["id"]
               for n in range(21)]
    history = sessions.get(DOT_SESSION)["messages"]
    tool = bind_session_memory(profile, dot, sessions.list_projects(), "之前归档了什么？",
                               history=history)["memory"][1]

    args = {"action": "search_history", "query": term}
    ids = []
    offset = 0
    while offset is not None:
        page = json.loads(tool(json.dumps({**args, "offset": offset})))
        ids.extend(entry["id"] for entry in page["entries"])
        next_offset = page["next_offset"]
        assert next_offset is None or next_offset > offset
        offset = next_offset
    assert ids == list(reversed(visible))
    for message_id in (history[0]["id"], hidden["id"]):
        assert "没有这条消息" in tool(json.dumps({"action": "read_history", "id": message_id}))
    redacted = json.loads(tool(json.dumps({"action": "read_history", "id": credential["id"]})))
    assert redacted["text"] and token not in redacted["text"]


def test_dot_hands_off_an_old_image_only_turn_to_the_project_workspace(tmp_path):
    catalog = tmp_path / "workflows"
    package = catalog / "project-maintenance"
    package.mkdir(parents=True)
    (package / "workflow.json").write_text(json.dumps({
        "name": package.name, "entry": "lead", "limits": {"shared_workspace": True},
        "workers": {"lead": {"role": "Inspect the project input.", "tools": ["report"]}},
    }), encoding="utf-8")
    sessions = SessionStore(tmp_path / ".sessions")
    project_id = sessions.create_project("蓝杉")["id"]
    sessions.create("Dot", personal=True)
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    goal = "用最早那张图调整蓝杉的登录界面"
    name = "登录界面参考.png"
    request = "确认开工，按此前那张原图修改蓝杉的登录界面。"
    image_bytes = _image().content
    encoded = base64.b64encode(image_bytes).decode("ascii")
    actions = []

    def respond(messages):
        if "模板 lead，" in messages[0]["content"]:
            return _report("PASS")
        tail = messages[-1]
        if tail["role"] == "user":
            assert tail["content"] == request
            assert image_id not in str(messages) and name not in str(messages)
            actions.append("type")
            return tool_chunks([("memory", {"action": "search_history", "query": "图片"})])
        assert tail["role"] == "tool" and encoded not in tail["content"]
        result = json.loads(tail["content"])
        if actions[-1] in ("type", "filename"):
            assert [entry["id"] for entry in result["entries"]] == [image_message]
            if actions[-1] == "type":
                actions.append("filename")
                return tool_chunks([("memory", {"action": "search_history", "query": name})])
            actions.append("read")
            return tool_chunks([("memory", {"action": "read_history", "id": result["entries"][0]["id"]})])
        if actions[-1] == "read":
            [attachment] = result["attachments"]
            assert attachment == {"id": image_id, "kind": "image", "name": name}
            actions.append("dispatch")
            return tool_chunks([("dot_projects", {"action": "maintain", "project_id": project_id,
                                                    "goal": goal, "attachment_ids": [attachment["id"]]})])
        assert actions[-1] == "dispatch" and result["id"]
        actions.append("reported")
        return tool_chunks([("report", {"verdict": "PASS", "summary": result["id"]})])

    manager = RunManager(tmp_path / "runs", catalog, lambda: FakeProvider(respond), external_tools_factory=build)
    with _local_server(manager) as origin:
        manager.project_tasks.bind(project_id, str(source_dir))
        attachment = {"kind": "image", "name": name, "media_type": "image/png", "data": encoded}
        with urlopen(Request(origin + "/sessions/dot/messages", data=json.dumps({
                "role": "user", "text": "", "attachments": [attachment]}).encode("utf-8")), timeout=8) as response:
            saved = json.load(response)
        image_message, image_id = saved["id"], saved["attachments"][0]["id"]
        for n in range(42):
            _post_message(origin, DOT_SESSION, f"常规进度 {n}。")
    with _local_server(manager) as reopened:
        request_id = _post_message(reopened, DOT_SESSION, request)
        run = {"id": _reply_to(reopened, DOT_SESSION, request_id)["text"]}
        assert actions == ["type", "filename", "read", "dispatch", "reported"]
        assert _wait(manager, run)["status"] == "done"
    workspace = manager.runs_root / run["id"] / "workspace"
    brief = json.loads((workspace / "forchat-input" / request_id / "brief.json").read_bytes())
    assert brief["goal"] == goal and brief["message_id"] == request_id
    [original] = brief["attachments"]
    assert (original["id"], original["message_id"], original["name"]) == (image_id, image_message, name)
    assert sha256((workspace / original["path"]).read_bytes()).hexdigest() == original["sha256"] == sha256(image_bytes).hexdigest()
