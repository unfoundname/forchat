from __future__ import annotations

import json

from forchat.memory_store import MemoryStore, project_scope
from forchat.session_store import SessionStore
from forchat.tools.memory import bind_session_memory


def test_dot_finds_project_scope_from_full_name_and_local_reference(tmp_path):
    sessions = SessionStore(tmp_path / "profile")
    dot = sessions.create("Dot", personal=True)
    small = sessions.create_project("蓝杉")
    desktop = sessions.create_project("蓝杉桌面")
    store = MemoryStore(sessions.root)
    chosen = project_scope(desktop["id"])
    store.save("personal", "默认颜色", "个人约定")
    store.save(project_scope(small["id"]), "默认颜色", "另一项目约定")
    original = store.save(chosen, "默认颜色", "旧项目约定")
    projects = sessions.list_projects()

    # A name shared with another project as a prefix identifies the full match.
    spec, lookup = bind_session_memory(sessions.root, dot, projects, "蓝杉桌面用什么颜色？")["memory"]
    assert json.loads(lookup(json.dumps({"action": "read", "id": original["id"]})))["text"] == "旧项目约定"
    history = [{"id": "earlier", "role": "user", "text": "只讨论蓝杉桌面。"}]
    spec, update = bind_session_memory(sessions.root, dot, projects,
                                       "请记住，这个项目以后使用黑白灰。", history=history)["memory"]
    assert "save" in spec["function"]["parameters"]["properties"]["action"]["enum"]
    payload = {"action": "save", "scope": chosen, "title": "默认颜色", "text": "黑白灰"}
    assert json.loads(update(json.dumps(payload)))["id"] == original["id"]
    assert store.list(chosen)[0]["text"] == "黑白灰"
    assert store.list("personal")[0]["text"] == "个人约定"
    assert store.list(project_scope(small["id"]))[0]["text"] == "另一项目约定"


def test_uncertain_project_reference_never_grants_personal_write(tmp_path):
    sessions = SessionStore(tmp_path / "profile")
    dot = sessions.create("Dot", personal=True)
    for name in ("蓝杉", "蓝杉桌面"):
        sessions.create_project(name)
    store = MemoryStore(sessions.root)
    keep = store.save("personal", "个人颜色习惯", "我喜欢紫色")
    for anchor, earlier in [
        ("请记住，该项目使用短编号。", []),
        ("请记住，该项目使用短编号。", ["蓝杉桌面与蓝杉采用不同的编号。"]),
        ("请记住，该项目使用短编号。", ["只看蓝杉。", "现在讨论另一个项目。"]),
        ("请记住，project:undefined 使用短编号。", []),
    ]:
        history = [{"role": "user", "text": text} for text in earlier]
        spec, tool = bind_session_memory(sessions.root, dot, sessions.list_projects(), anchor,
                                         history=history)["memory"]
        assert "save" not in spec["function"]["parameters"]["properties"]["action"]["enum"]
        assert "个人颜色习惯" not in spec["function"]["description"]
        assert "当前项目不明确" in tool('{"action":"index"}')
        assert "没有这个分区" in tool('{"action":"save","scope":"personal","title":"编号","text":"短"}')
    assert store.list("personal") == [keep]
    spec, tool = bind_session_memory(sessions.root, dot, sessions.list_projects(),
                                     "请记住，我的回复偏好是简短。")["memory"]
    assert json.loads(tool('{"action":"save","title":"回复","text":"简短"}'))["scope"] == "personal"


def test_dot_updates_a_named_project_memory_in_place(tmp_path):
    sessions = SessionStore(tmp_path / "profile")
    dot = sessions.create("Dot", personal=True)
    production = project_scope(sessions.create_project("霁光正式台")["id"])
    experiment = project_scope(sessions.create_project("霁光实验台")["id"])
    store = MemoryStore(sessions.root)
    title = "导出设置"
    original = store.save(production, title, "16:40 / CSV / A406")
    other = store.save(experiment, title, "21:55 / XML / B755")
    latest = "请更新霁光正式台原有的导出设置记忆：使用 07:35 / JSONL / A735。"
    projects = sessions.list_projects()
    spec, update = bind_session_memory(sessions.root, dot, projects, latest)["memory"]
    actions = spec["function"]["parameters"]["properties"]["action"]["enum"]
    assert "save" in actions
    payload = {"action": "save", "scope": production, "title": title, "text": "07:35 / JSONL / A735"}
    assert json.loads(update(json.dumps(payload)))["id"] == original["id"]
    assert [(row["id"], row["text"]) for row in store.list(production)] == [(original["id"], payload["text"])]
    assert store.list(experiment) == [other]
    assert store.list("personal") == []

    for question in ("更新霁光正式台原有的导出设置记忆有什么用？",
                     "请更新霁光正式台与霁光实验台的导出设置记忆：格式改成 PDF。",
                     "请更新霁光正式台的文档，再查阅原有的导出设置记忆。"):
        spec, update = bind_session_memory(sessions.root, dot, projects, question)["memory"]
        assert "save" not in spec["function"]["parameters"]["properties"]["action"]["enum"]
        assert "没有这个分区" in update(json.dumps(payload))
