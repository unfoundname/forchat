"""Dot can toggle one project's live runs without reopening finished work."""
import json

from test_run_scheduler import ROOT, HoldingPool

from forchat.providers import FakeProvider, tool_chunks
from forchat.server_manager import RunManager
from forchat.session_http import personal_dispatch_tools
from forchat.session_store import DOT_SESSION, SessionStore


def test_dot_toggles_selected_project_run_without_duplicate_delivery(tmp_path):
    pool = HoldingPool()
    provider = FakeProvider([tool_chunks([("report", {"verdict": "PASS", "summary": "finished"})])])
    manager = RunManager(tmp_path / "runs", ROOT / "examples" / "workflows", lambda: provider, thread_pool=pool)
    store = SessionStore(tmp_path / "sessions")
    project = store.create_project("小信")
    other = store.create_project("另一个项目")
    session = store.create("开发", project["id"], project["name"])
    store.create("Dot", personal=True)
    message = store.add_message(DOT_SESSION, "user", "请暂停这个项目的运行")
    store.select_dot_project(project["id"])
    tool = personal_dispatch_tools(manager, store, message["id"], None)["dot_projects"][1]
    run_id = manager.start("minimal", "test")["id"]
    store.attach_run(session["id"], run_id)

    def call(action, **extra):
        return tool(json.dumps({"action": action, "run_id": run_id, **extra}))

    assert "请选择该项目运行记录" in call("pause", project_id=other["id"])
    assert manager.scheduled_run_status(run_id) == "queued"
    assert json.loads(call("pause")) == {
        "project_id": project["id"], "run_id": run_id, "status": "paused", "changed": True,
    }
    assert not json.loads(call("pause"))["changed"]
    message = store.add_message(DOT_SESSION, "user", "继续刚才暂停的运行")
    assert call("resume").startswith("错误")
    assert manager.scheduled_run_status(run_id) == "paused"
    tool = personal_dispatch_tools(manager, store, message["id"], None)["dot_projects"][1]
    assert json.loads(call("resume"))["changed"]
    assert not json.loads(call("resume"))["changed"]
    for callback in list(pool.tasks):
        callback()
    assert provider.calls == 1 and manager.status(run_id)["status"] == "done"
    assert "历史运行" in call("resume")
    assert manager.resume(run_id, active_only=True) is False
    assert len(pool.tasks) == 2
