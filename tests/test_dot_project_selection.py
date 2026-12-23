"""Dot's directory actions use the project registry and a durable, personal selection."""
import json

from test_project_tasks import _report

from forchat.project_tasks import ProjectTasks
from forchat.providers import FakeProvider
from forchat.server_manager import RunManager
from forchat.session_http import personal_dispatch_tools
from forchat.session_store import DOT_SESSION, SessionStore
from forchat.tools.memory import bind_session_memory
from forchat.workflow_registry import WorkflowRegistry


def test_create_project_and_read_docs_in_the_same_turn_then_reopen(tmp_path):
    store = SessionStore(tmp_path / "profile")
    session = store.create("Dot", personal=True, access_mode="full")
    manager = RunManager(tmp_path / "runs", tmp_path / "workflows", lambda: FakeProvider([]))
    manager.project_tasks = ProjectTasks(manager, store)
    other = tmp_path / "游戏手柄"
    other.mkdir()
    (other / "README.md").write_text("手柄的使用说明。", encoding="utf-8")
    msg = store.add_message(DOT_SESSION, "user", f"把现有目录 {other} 建成游戏手柄项目，然后读项目说明。")
    project = personal_dispatch_tools(manager, store, msg["id"], None)["dot_projects"][1]
    memory = bind_session_memory(store.root, session, store.list_projects(), msg["text"],
                                 project_tasks=manager.project_tasks)["memory"][1]
    args = json.dumps({"action": "create", "name": "游戏手柄", "source": str(other), "mode": "existing"})
    created = json.loads(project(args))
    assert json.loads(project(args)) == created  # repeat without creating a second project
    assert json.loads(memory('{"action":"read_doc","path":"README.md"}'))["text"] == "手柄的使用说明。"
    assert store.get(DOT_SESSION)["project_id"] == session["project_id"]
    reopened = SessionStore(store.root)
    assert reopened.dot_selected_project()["id"] == created["project_id"]
    assert manager.project_tasks.binding(created["project_id"])["source"] == str(other)
    assert manager.list_runs() == []


def test_create_or_bind_local_sources_respects_message_access(tmp_path):
    store = SessionStore(tmp_path / "profile")
    store.create("Dot", personal=True)
    manager = RunManager(tmp_path / "runs", tmp_path / "workflows", lambda: FakeProvider([]))
    existing = store.create_project("已有")
    source = tmp_path / "new-project"
    args = json.dumps({"action": "create", "source": str(source), "mode": "empty", "name": "新项目"})
    msg = store.add_message(DOT_SESSION, "user", "新建项目")
    tool = personal_dispatch_tools(manager, store, msg["id"], None)["dot_projects"][1]
    assert "完全访问" in tool(args)
    assert not source.exists()
    store.set_access_mode(DOT_SESSION, "full")
    assert "完全访问" in tool(args)
    new_msg = store.add_message(DOT_SESSION, "user", "按该目录创建")
    tool = personal_dispatch_tools(manager, store, new_msg["id"], None)["dot_projects"][1]
    result = json.loads(tool(args))
    assert source.is_dir() and result["source"] == str(source)
    repository = tmp_path / "existing"
    repository.mkdir()
    bound = json.loads(tool(json.dumps({"action": "bind", "project_id": existing["id"], "source": str(repository)})))
    assert bound["source"] == str(repository) and store.dot_selected_project()["id"] == existing["id"]
    assert json.loads(tool(json.dumps({"action": "select", "project_id": result["project_id"]})))["selected"]


def test_submit_one_new_project_reuses_the_actual_run(tmp_path):
    folder = tmp_path / "workflows" / "sample"
    folder.mkdir(parents=True)
    (folder / "workflow.json").write_text(json.dumps({
        "name": "sample", "entry": "lead", "workers": {"lead": {"role": "deliver", "tools": ["report"]}},
    }), encoding="utf-8")
    manager = RunManager(tmp_path / "runs", folder.parent, lambda: FakeProvider(lambda _: _report("PASS")))
    manager.workflow_registry = WorkflowRegistry(folder.parent, tmp_path / "installed", tmp_path / "registry.json")
    store = SessionStore(tmp_path / "profile")
    store.create("Dot", personal=True, workflow_id="sample")
    msg = store.add_message(DOT_SESSION, "user", "用独立运行目录，先开工一个游戏手柄项目。")
    tool = personal_dispatch_tools(manager, store, msg["id"], "sample")["dot_projects"][1]
    args = json.dumps({"action": "submit", "workflow_id": "sample",
                       "projects": [{"name": "游戏手柄", "goal": "验证控制器输入"}]})
    first = json.loads(tool(args))
    assert len(first["projects"]) == 1
    assert manager.status(first["projects"][0]["run_id"])
    assert json.loads(tool(args))["projects"][0]["run_id"] == first["projects"][0]["run_id"]
