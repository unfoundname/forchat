"""User-owned knowledge reaches the designated reader as reference data only."""
from __future__ import annotations

import json

import pytest
from test_requirement_plan import _specs, _workflow

from forchat.memory_store import MemoryConflict, MemoryStore, project_scope
from forchat.primitives import Runtime, RunWorkspace, WorkerInstance
from forchat.providers import FakeProvider
from forchat.run_memory import FrozenRunMemory, snapshot_run_memory
from forchat.server_manager import RunManager
from forchat.session_store import DOT_SESSION
from forchat.tool_bridge import build
from forchat.tools.memory import bind_session_memory


def test_loading_mode_survives_reopen_and_concurrent_changes(tmp_path):
    store = MemoryStore(tmp_path)
    note = store.save("personal", "指南", "原文", loading="startup")
    reopened = MemoryStore(tmp_path)
    assert reopened.get("personal", note["id"]) == note
    updated = reopened.save("personal", "新指南", "新内容", id=note["id"],
                            expected_updated_at=note["updatedAt"])
    assert updated["loading"] == "startup"
    with pytest.raises(MemoryConflict):
        store.save("personal", "旧版", "不能覆盖", id=note["id"], expected_updated_at=note["updatedAt"])
    with pytest.raises(MemoryConflict):
        store.forget("personal", note["id"], expected_updated_at=note["updatedAt"])
    with pytest.raises(ValueError):
        store.save("personal", "标题", "正文", loading="always_allow")
    assert store.get("personal", note["id"]) == updated
    assert store.save("personal", "普通", "按需")["loading"] == "on_demand"


def test_latest_startup_note_survives_equal_clock_ticks_and_reopening(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from uuid import UUID

    from forchat import memory_store

    identifiers = iter([UUID(int=2), UUID(int=1)])
    monkeypatch.setattr(memory_store, "uuid4", lambda: next(identifiers))
    monkeypatch.setattr(memory_store, "time", SimpleNamespace(time=lambda: 1700000000.0))
    old = MemoryStore(tmp_path).save("personal", "旧", "旧资料", loading="startup")
    latest = MemoryStore(tmp_path).save("personal", "新", "新资料", loading="startup")
    assert MemoryStore(tmp_path).entries("personal") == [latest, old]
    saved = MemoryStore(tmp_path).save("personal", "旧", "已更新", id=old["id"],
                                       expected_updated_at=old["updatedAt"])
    assert saved["updatedAt"] > latest["updatedAt"] > old["updatedAt"]
    assert saved["createdAt"] == old["createdAt"]
    assert MemoryStore(tmp_path).entries("personal") == [saved, latest]


def test_loading_preview_follows_full_scope_even_when_search_hides_the_newest_note(tmp_path):
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    from test_dot_memory_runtime import _local_server
    from test_server import _manager

    from forchat.session_store import SessionStore

    profile = tmp_path / ".sessions"
    SessionStore(profile).ensure_projects([{"id": "p1", "name": "示例"}])
    with _local_server(_manager(tmp_path)) as base:
        def call(body=None, suffix=""):
            payload = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
            request = Request(base + "/memory/project%3Ap1" + suffix, data=payload,
                              headers={"Content-Type": "application/json"})
            with urlopen(request, timeout=5) as reply:
                return json.load(reply)

        large = {"text": "旧" * 7000, "title": "old", "loading": "startup"}
        saved = call(large)
        latest = call({**large, "title": "new", "text": "新" * 7000})
        page = call(suffix="?q=old&limit=1")
        assert page["startup"]["ids"] == [latest["id"]] and page["startup"]["deferred"] == 1
        assert page["entries"] == [saved]
        body = {**large, "id": saved["id"], "expectedUpdatedAt": saved["updatedAt"]}
        updated = call({**body, "text": "new note"})
        assert set(call()["startup"]["ids"]) == {latest["id"], saved["id"]}
        with pytest.raises(HTTPError) as error:
            call(body)
        assert error.value.code == 409
        with pytest.raises(HTTPError) as error:
            call({"id": saved["id"], "expectedUpdatedAt": saved["updatedAt"]}, "/forget")
        assert error.value.code == 409
        with pytest.raises(HTTPError) as error:
            call({**body, "expectedUpdatedAt": updated["updatedAt"], "loading": "execute"})
        assert error.value.code == 400
        assert call({"id": saved["id"], "expectedUpdatedAt": updated["updatedAt"]}, "/forget")["forgotten"]
        assert call()["entries"] == [latest]


def test_legacy_knowledge_remains_searchable_without_automatic_injection(tmp_path):
    store = MemoryStore(tmp_path)
    saved = store.save("personal", "Legacy", "body")
    path, = (tmp_path / "memory" / "personal").glob("*.md")
    original = path.read_text(encoding="utf-8")
    path.write_text(original.replace(',"loading":"on_demand"', ''), encoding="utf-8")
    assert store.get("personal", saved["id"]) == saved
    tools = bind_session_memory(tmp_path, {"id": DOT_SESSION}, [], "继续")
    assert not tools["memory"][1].initial_reference


def _runtime(tmp_path, run, tools=None):
    project = tmp_path / "workspace"
    project.mkdir(exist_ok=True)
    definition, external = RunManager._run_references(_workflow(), run, project, build())
    return Runtime(definition, FakeProvider([]), run, workspace=RunWorkspace.at(project),
                   external_tools=external if tools is None else tools)


def _close(rt):
    rt.scheduler.shutdown()
    rt.log.close()


def test_scoped_memory_survives_real_worker_process_without_packing_private_content(tmp_path, monkeypatch):
    from forchat import exec as exec_mod
    from forchat.primitives import WorkflowDef
    from forchat.providers import tool_chunks

    run = tmp_path / "run"
    run.mkdir()
    scope = project_scope("p1")
    store = MemoryStore(tmp_path)
    pinned = store.save(scope, "agreement", "earlier-project-note", loading="startup")
    found = store.save(scope, "notes", "read-only secondary reference")
    store.save("personal", "other", "personal-hidden", loading="startup")
    snapshot_run_memory(run, tmp_path, (tmp_path, "p1"))
    store.save(scope, "changed", "later-project-note", id=pinned["id"])
    definition = WorkflowDef.from_dict({
        "name": "process-check", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "Integrate", "tools": ["spawn", "report"], "can_spawn": ["review"]},
            "review": {"role": "Verify", "explicit_tools": True, "tools": ["memory", "report"]},
        },
    }, tmp_path, known_tools=set(build()))
    workspace = RunWorkspace.at(tmp_path / "product")
    definition, tools = RunManager._run_references(definition, run, workspace.root, build())
    done = tool_chunks([("report", {"verdict": "PASS", "summary": "Verified."})])
    script = tmp_path / "child.json"
    script.write_text(json.dumps([tool_chunks([("memory", {"action": "read", "id": found["id"]})]), done]))
    monkeypatch.setenv("FORCHAT_CHILD_SCRIPT", str(script))
    parent = FakeProvider([tool_chunks([("spawn", {"template": "review", "task": "Check", "wait": True})]), done])
    rt = Runtime(definition, parent, run, process_workers=True, spawn_process=exec_mod.spawn,
                 workspace=workspace, external_tools=tools)
    try:
        rt.start("Deliver")
        child = rt.workers["n002-review"]
        assert (run / "workers" / "n002-review.result.json").is_file()
        assert child.status == "done", rt.log.query(type="worker_error")
        payload = rt._worker_payload(child)
        submitted = json.dumps(payload)
        assert payload["run_memory_sha256"] == FrozenRunMemory(run).digest
        assert all(s not in submitted for s in ("earlier-project-note", "personal-hidden", "secondary reference"))
        messages = rt.load_worker_state(child.id)["messages"]
        assert "earlier-project-note" in str(messages)
        assert any(m["role"] == "tool" and "read-only secondary reference" in m["content"] for m in messages)
        assert not any(s in str(messages) for s in ("later-project-note", "personal-hidden"))
        with pytest.raises(ValueError, match="快照"):
            FrozenRunMemory(tmp_path).tools(expected_digest=payload["run_memory_sha256"])
        with pytest.raises(ValueError, match="快照"):
            FrozenRunMemory(run).tools(expected_digest="0" * 64)
    finally:
        _close(rt)


def test_v5_loads_only_pinned_project_knowledge_on_root_work_and_review(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    store = MemoryStore(tmp_path)
    scope = project_scope("p1")
    store.save("personal", "个人", "私人内容", loading="startup")
    store.save(project_scope("p2"), "其他项目", "其他项目内容", loading="startup")
    note = store.save(scope, "项目约定", "首轮约定 git_status @@IMAGE:x@@", loading="startup")
    for i in range(44):
        store.save(scope, "查阅" + str(i), "普通资料内容" + str(i))
    snapshot_run_memory(run, tmp_path, (tmp_path, "p1"))
    store.save(scope, "修改", "后来的内容", id=note["id"])
    rt = _runtime(tmp_path, run)
    try:
        assert "memory" not in rt.host_bound_tools
        for name in ("root", "work", "reviewer"):
            worker = WorkerInstance("n-" + name, name, "本轮的目标", parent_id="r" if name != "root" else None)
            tpl = rt.wf.workers[name]
            messages = rt._initial_messages(worker, tpl)
            assert "首轮约定" not in messages[0]["content"]
            assert messages[-1]["content"] == "本轮的目标"
            seen = str(messages)
            assert seen.count("首轮约定 git_status") == 1
            assert not any(s in seen for s in ("@@IMAGE:", "私人内容", "其他项目内容", "后来的内容", "普通资料内容"))
            actions = _specs(rt, worker)["memory"]["properties"]["action"]["enum"]
            assert "read" in actions and "search" in actions and "save" not in actions
        _, invoke = rt.external["memory"]
        page = json.loads(invoke(json.dumps({"action": "search", "query": "普通资料内容"}, ensure_ascii=False)))
        assert len(page["entries"]) == 24 and page["next_offset"] == 24
        later = json.loads(invoke(json.dumps({"action": "search", "query": "普通资料内容", "offset": 24},
                                             ensure_ascii=False)))
        assert len(later["entries"]) == 20 and not later["next_offset"]
        assert "私人内容" not in invoke(json.dumps({"action": "index", "scope": "personal"}))
        assert not list(rt.workspace.root.iterdir())
        assert len(FrozenRunMemory(run).list(scope)) == 45
    finally:
        _close(rt)


def test_turned_off_or_empty_library_has_no_unbound_v5_tool(tmp_path):
    store = MemoryStore(tmp_path)
    store.save(project_scope("p1"), "项目约定", "不可加载", loading="startup")
    store.set_enabled(False)
    run = tmp_path / "run"
    run.mkdir()
    snapshot_run_memory(run, tmp_path, (tmp_path, "p1"))
    rt = _runtime(tmp_path, run)
    try:
        worker = WorkerInstance("r", "root", "目标")
        assert "memory" not in _specs(rt, worker)
        assert "不可加载" not in str(rt._initial_messages(worker, rt.wf.workers["root"]))
    finally:
        _close(rt)


def test_personal_and_project_chat_have_separate_reference_data_and_can_page_by_offset(tmp_path):
    store = MemoryStore(tmp_path)
    store.save("personal", "个人偏好", "个人内容", loading="startup")
    scope = project_scope("p1")
    store.save(scope, "项目偏好", "项目内容", loading="startup")
    large = store.save(scope, "长文", "@@" * 4000)
    for session, expected, other in (({"id": DOT_SESSION}, "个人内容", "项目内容"),
                                     ({"id": "s-one", "project_id": "p1"}, "项目内容", "个人内容")):
        tools = bind_session_memory(tmp_path, session, [{"id": "p1", "name": "示例"}], "继续")
        rt = _runtime(tmp_path, tmp_path / session["id"], tools)
        try:
            assert "memory" in rt.host_bound_tools
            worker = WorkerInstance("r", "root", "当前任务", inherited_messages=[{"role": "user", "content": "继续"}])
            messages = rt._initial_messages(worker, rt.wf.workers["root"])
            assert expected in str(messages[1:-1]) and other not in str(messages)
            assert messages[-1]["content"] == "继续"
        finally:
            _close(rt)
    invoke = tools["memory"][1]
    cursor, text = 0, ""
    while cursor is not None:
        data = invoke(json.dumps({"action": "read", "id": large["id"], "offset": cursor}))
        assert len(data) <= 12000 and "@@" not in data
        result = json.loads(data)
        text += result["text"]
        cursor = result["next_offset"]
        assert cursor is None or cursor == len(text)
    assert text == large["text"]
