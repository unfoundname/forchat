"""Desktop navigation uses the same persistent session and run identities as the API."""
import json
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import Request, urlopen

import pytest
from test_server import _manager

from forchat.desktop_workspace import workspace_snapshot
from forchat.server import _make_handler
from forchat.session_store import SessionStore


@pytest.mark.parametrize(("reason", "verdict", "reported", "outcome"), [
    ("stop", "PARTIAL", None, "partial"), ("stop", "FAIL", True, "rejected"),
    ("budget_hard", "FAIL", False, "budget_hard"), ("stop", "FAIL", False, "missing_report"),
])
def test_project_run_separates_root_delivery_from_failed_execution(tmp_path, reason, verdict, reported, outcome):
    manager = _manager(tmp_path)
    store = SessionStore(tmp_path / "sessions")
    project = store.create_project("交付状态")
    session = store.create("开发", project["id"], project["name"])
    store.attach_run(session["id"], "run-example")
    directory = manager.runs_root / "run-example"
    directory.mkdir(parents=True)
    summary = {"verdict": verdict, "summary": "交付记录", "unresolved": ["缺少安装后实测"]}
    journal = [
        {"type": "worker_created", "worker_id": "main", "template": "main", "parent": None},
        {"type": "worker_done", "worker_id": "main", "status": "failed", "reason": reason,
         **({"reported": reported} if reported is not None else {})},
        {"type": "report", "worker_id": "main", "report": summary},
        {"type": "run_finished", "status": "failed"},
    ]
    (directory / "events.jsonl").write_text(
        "".join(json.dumps(dict(event, ts=index)) + "\n" for index, event in enumerate(journal, 1)), encoding="utf8",
    )
    record = next(p for p in workspace_snapshot(store, manager)["projects"] if p["id"] == project["id"])["runs"][0]
    assert record["status"] == "failed" and record["outcome"] == outcome
    if outcome == "partial":
        assert record["outcomeDetail"] == "缺少安装后实测"


def test_project_cards_read_scheduler_activity_without_replaying_live_journals(tmp_path):
    manager = _manager(tmp_path)
    store = SessionStore(tmp_path / ".sessions")
    project = store.create_project("进行中")
    session = store.create("日常任务", project["id"], project["name"])
    store.attach_run(session["id"], "live-run")
    runtime = SimpleNamespace(_lock=threading.Lock(), paused=False, workers={
        "lead": SimpleNamespace(status="running", task="正在核对本次文件")
    })
    manager._runtimes["live-run"] = runtime
    with patch.object(manager, "_queued_state", return_value="running"), \
         patch.object(manager, "status", side_effect=AssertionError("unneeded run journal")), \
         patch.object(manager, "live", side_effect=AssertionError("unneeded worker transcripts")):
        def record():
            projects = workspace_snapshot(store, manager)["projects"]
            return next(p for p in projects if p["id"] == project["id"])["runs"][0]
        assert record()["task"] == "正在核对本次文件"
        runtime.paused = True
        assert record()["status"] == "paused"


def test_workspace_keeps_dot_separate_and_routes_project_history(tmp_path):
    manager = _manager(tmp_path)
    store = SessionStore(tmp_path / ".sessions")
    first = store.create_project("中文项目")
    session = store.create("交付复核", first["id"], first["name"], workflow_id="分析")
    for run_id, workflow, started_at in (("old-record", "项目起程", 100.0), ("new-record", "前端重构", 200.0)):
        directory = manager.runs_root / run_id
        directory.mkdir(parents=True)
        (directory / "workflow.json").write_text(json.dumps({"name": workflow}), encoding="utf-8")
        events = [{"type": "workspace_created", "ts": started_at},
                  {"type": "run_finished", "ts": started_at + 1, "status": "done"}]
        (directory / "events.jsonl").write_text(
            "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
        store.add_brief(session["id"], run_id, "验收目标")
        store.attach_run(session["id"], run_id)
    store.set_workflow(session["id"], "下一轮搭建")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(route, payload=None):
        body = None if payload is None else json.dumps(payload).encode()
        request = Request(f"http://127.0.0.1:{server.server_port}" + route, data=body,
                          headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=5) as response:
            return json.loads(response.read())

    try:
        assert call("/workspace")["dot"] is None
        assert call("/sessions/dot", {})["id"] == call("/sessions/dot", {})["id"] == "dot"
        initial = call("/workspace")
        assert initial["dot"]["title"] == "你的 Dot"
        assert all(p["id"] != "dot" for p in initial["projects"])
        project = next(p for p in initial["projects"] if p["id"] == first["id"])
        assert project["createdAt"] == first["created_at"]
        assert project["sessions"][0]["createdAt"] == session["created_at"]
        assert [r["id"] for r in project["runs"]] == ["new-record", "old-record"]
        assert [(r["workflowId"], r["startedAt"]) for r in project["runs"]] == [
            ("前端重构", 200.0), ("项目起程", 100.0)]
        assert project["sessions"][0]["workflowId"] == "下一轮搭建"
        assert all(r["sessionId"] == session["id"] for r in project["runs"])
        assert "messages" not in project["sessions"][0]
        route = f"/sessions/{session['id']}/navigation"
        call(route, {"action": "rename", "title": "验收清单"})
        assert call(f"/sessions/{session['id']}")["title"] == "验收清单"
        call(route, {"action": "archive"})
        project = next(p for p in call("/workspace")["projects"] if p["id"] == first["id"])
        assert project["sessions"][0]["archived"] and len(project["runs"]) == 2
        assert SessionStore(store.root).get(session["id"])["visibility"] == "archived"
        assert call(route, {"action": "restore"}) == {"saved": True}
        project = next(p for p in call("/workspace")["projects"] if p["id"] == first["id"])
        assert project["sessions"][0]["id"] == session["id"] and not project["sessions"][0]["archived"]
        assert [r["workflowId"] for r in project["runs"]] == ["前端重构", "项目起程"]
    finally:
        server.shutdown()
        server.server_close()


def test_history_keeps_old_links_without_guessing_the_workflow(tmp_path):
    manager = _manager(tmp_path)
    store = SessionStore(tmp_path / ".sessions")
    for name in ("甲", "乙"):
        project = store.create_project(name)
        session = store.create("后续任务", project["id"], name, workflow_id="下一次")
        store.attach_run(session["id"], "imported-record")
    projects = {project["name"]: project for project in workspace_snapshot(store, manager)["projects"]}
    for name in ("甲", "乙"):
        [run] = projects[name]["runs"]
        assert run["id"] == "imported-record"
        assert run["workflowId"] is None and run["startedAt"] is None
