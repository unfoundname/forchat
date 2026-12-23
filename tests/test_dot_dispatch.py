"""Personal Dot dispatches real isolated run IDs; ordinary chats retain their own scope."""
from __future__ import annotations

import json
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from test_project_tasks import _wait

from forchat.dot_dispatch import DotDispatch, DotInputError
from forchat.primitives.store import EventLog
from forchat.providers import FakeProvider, tool_chunks
from forchat.server import _make_handler
from forchat.server_manager import RunManager
from forchat.session_http import _workflow_available
from forchat.session_store import SessionStore
from forchat.tool_bridge import build
from forchat.workflow_registry import WorkflowRegistry


def test_personal_dot_submits_pinned_projects_and_regular_sessions_cannot(tmp_path, monkeypatch):
    builtin = tmp_path / "catalog"
    for name in ("chosen", "disabled", "scoped"):
        package = builtin / name
        package.mkdir(parents=True)
        worker = {"role": "Deliver the requested project.", "tools": ["report"]}
        if name == "scoped":
            worker.update(require_checks=True, check_scope_source={"path": "intake.json", "key": "acceptance"},
                          tools=["run_checks", "report"])
        (package / "workflow.json").write_text(json.dumps({
            "name": name, "version": 9, "entry": "root", "workers": {"root": worker},
        }), encoding="utf-8")
    registry = WorkflowRegistry(builtin, tmp_path / "installed", tmp_path / "registry.json")
    registry.set_enabled("disabled", False)
    sessions = SessionStore(tmp_path / "sessions")
    monkeypatch.setattr("forchat.session_http._REGISTRY", registry)
    monkeypatch.setattr("forchat.server.SessionStore", lambda _: sessions)
    projects = [{"name": "甲", "goal": "第一件产品"}, {"name": "乙", "goal": "第二件产品"}]
    captured = {}
    offered = {}
    report = tool_chunks([("report", {"verdict": "PASS", "summary": "完成"})])

    def respond(messages):
        goal = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        if goal not in ("dispatch", "other chat", "fail safely", "clone seeds"):
            return report
        results = [m["content"] for m in messages if m["role"] == "tool"]
        captured[goal] = results
        if goal == "dispatch":
            calls = [
                {"action": "inventory"}, {"action": "submit", "workflow_id": "chosen", "projects": projects},
                {"action": "submit", "workflow_id": "chosen", "projects": projects},
                {"action": "submit", "workflow_id": "chosen", "projects": [*projects, {"name": "多余", "goal": "不应启动"}]},
            ]
            if len(results) == 4:
                return tool_chunks([("dot_projects", {"action": "status", "batch_id": json.loads(results[1])["batch_id"]})])
        elif goal == "fail safely":
            fresh = [{"name": "新一", "goal": "one"}, {"name": "新二", "goal": "two"}]
            calls = [{"action": "submit", "workflow_id": "chosen", "projects": projects},
                     {"action": "submit", "workflow_id": "disabled", "projects": fresh},
                     {"action": "submit", "workflow_id": "scoped", "projects": fresh},
                     {"action": "submit", "workflow_id": "chosen", "projects": [{**p, "seed": {"path": "../"}} for p in fresh]}]
        elif goal == "clone seeds":
            origin = json.loads(captured["dispatch"][1])
            copies = [{"name": p["name"] + "续", "goal": p["goal"], "seed": {
                "batch_id": origin["batch_id"], "project_id": row["project_id"]}}
                for p, row in zip(projects, origin["projects"])]
            calls = [{"action": "submit", "workflow_id": "chosen", "projects": copies}]
        else:
            calls = []
        return tool_chunks([("dot_projects", calls[len(results)])]) if len(results) < len(calls) else report

    class Provider(FakeProvider):
        def stream(self, model, messages, tools=None):
            prompt = next(m["content"] for m in reversed(messages) if m["role"] == "user")
            offered[prompt] = {t["function"]["name"] for t in tools or []}
            return super().stream(model, messages, tools)

    manager = RunManager(tmp_path / "runs", builtin, lambda: Provider(respond), external_tools_factory=build)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    root = f"http://127.0.0.1:{server.server_port}"

    def request(route, data=None):
        body = json.dumps(data).encode() if data is not None else None
        with urllib.request.urlopen(root + route, body, timeout=25) as response:
            return response.read()

    def turn(identity, prompt):
        prefix = "/sessions/" + identity
        msg = json.loads(request(prefix + "/messages", {"text": prompt, "role": "user"}))
        frames = request(prefix + "/reply-stream", {"message_id": msg["id"]}).decode().splitlines()
        final = json.loads([line[6:] for line in frames if line.startswith("data: ")][-1])
        assert final.get("done") is True, final

    try:
        dot = json.loads(request("/sessions/dot", {}))["id"]
        turn(dot, "dispatch")
        results = captured["dispatch"]
        inventory = json.loads(results[0])
        assert {w["id"] for w in inventory["workflows"]} == {"chosen", "scoped"}
        assert str(tmp_path) not in "".join(results)
        batch = json.loads(results[1])
        again = json.loads(results[2])
        assert results[3].startswith("错误：")
        assert batch["batch_id"] == again["batch_id"] == json.loads(results[4])["batch_id"]
        run_ids = {r["run_id"] for r in batch["projects"]}
        assert len(run_ids) == 2 and all(manager.status(r) for r in run_ids)
        assert set(run_ids) == {r["run_id"] for r in again["projects"]}
        snapshot = json.loads(request("/workspace"))
        assert {p["name"] for p in snapshot["projects"]} == {"默认项目", "甲", "乙"}
        assert {c["runId"] for c in snapshot["batches"][0]["cards"]} == run_ids
        assert json.loads((manager.runs_root / ".batches" / batch["batch_id"] / "resolved" / "workflow.json")
                          .read_bytes())["version"] == 9
        turn(dot, "fail safely")
        assert all(result.startswith("错误：") for result in captured["fail safely"])
        assert len(list((manager.runs_root / ".batches").glob("*/batch.json"))) == 1
        turn(dot, "clone seeds")
        cloned = json.loads(captured["clone seeds"][0])
        assert not run_ids.intersection({r["run_id"] for r in cloned["projects"]})
        normal = json.loads(request("/sessions", {"title": "Dot", "project_id": "dot", "access_mode": "full"}))
        turn(normal["id"], "other chat")
        assert "dot_projects" in offered["dispatch"] and "dot_projects" not in offered["other chat"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_concurrent_dot_submission_has_one_batch_and_one_id_per_project(tmp_path):
    folder = tmp_path / "workflows" / "shared"
    folder.mkdir(parents=True)
    (folder / "workflow.json").write_text(json.dumps({"name": "shared", "entry": "root",
        "workers": {"root": {"role": "Deliver", "tools": ["report"]}}}), encoding="utf-8")
    registry = WorkflowRegistry(folder.parent, tmp_path / "installed", tmp_path / "registry.json")
    store = SessionStore(tmp_path / "sessions")
    manager = RunManager(tmp_path / "runs", folder.parent,
                         lambda: FakeProvider(lambda _: tool_chunks([("report", {"verdict": "PASS", "summary": "OK"})])),
                         external_tools_factory=build)
    session = store.create("Dot", personal=True, workflow_id="shared")
    source = store.add_message(session["id"], "user", "开始这两个项目")
    dispatch = DotDispatch(manager, store, registry, source["id"], _workflow_available, session_workflow="shared")
    projects = [{"name": name, "goal": name} for name in ("Alpha", "Beta")]
    with pytest.raises(DotInputError, match="工作流不存在"):
        dispatch.submit("other", projects)
    assert not manager.list_runs()
    gate = threading.Barrier(2)

    def simultaneous_submit():
        gate.wait(timeout=5)
        try:
            return dispatch.submit("shared", projects)
        except RuntimeError as exc:
            # A concurrent process holding the execution lock may require replay.
            assert "already executing" in str(exc)
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: simultaneous_submit(), range(2)))
    recorded = dispatch.submit("shared", projects)
    assert any(results)
    assert {result["batch_id"] for result in results if result} == {recorded["batch_id"]}
    assert len({item["run_id"] for item in recorded["projects"]}) == 2
    assert len(list(manager.runs_root.glob("batch-*"))) == 2
    assert len(list((manager.runs_root / ".batches").glob("*/batch.json"))) == 1
    assert {item["name"] for item in store.list_projects()} == {"默认项目", "Alpha", "Beta"}


def test_dot_maintain_honors_confirmed_turn_and_workflow(tmp_path):
    from forchat.project_tasks import ProjectTasks
    from forchat.session_http import personal_dispatch_tools

    package = tmp_path / "heavy"
    package.mkdir()
    (package / "workflow.json").write_text(json.dumps({
        "name": "heavy", "entry": "lead", "workers": {
            "lead": {"role": "Build.", "can_spawn": ["review"], "required_review": "review",
                     "tools": ["spawn", "report"]},
            "review": {"role": "Review.", "tools": ["report"]},
        },
    }), encoding="utf-8")
    store = SessionStore(tmp_path / "sessions")
    project = store.create_project("通讯")
    session = store.create("Dot", personal=True, workflow_id="heavy")
    manager = RunManager(tmp_path / "runs", tmp_path, lambda: FakeProvider(
        lambda _: tool_chunks([("report", {"verdict": "FAIL", "summary": "测试本轮的交接输入"})])))
    tasks = manager.project_tasks = ProjectTasks(manager, store)
    source = tmp_path / "source"
    source.mkdir()
    tasks.bind(project["id"], str(source))

    def bound_tool(message):
        return personal_dispatch_tools(manager, store, message["id"], "heavy")["dot_projects"][1]

    initial = store.add_message(session["id"], "user", "项目先做绿色主题，开始吧")
    request = {"action": "maintain", "project_id": project["id"], "goal": "使用绿色主题", "attachment_ids": []}
    old_tool = bound_tool(initial)
    revised = store.add_message(session["id"], "user", "撤回绿色，改为黑白灰，开始吧")
    assert "新消息" in old_tool(json.dumps(request))
    assert not manager.list_runs()

    tool = bound_tool(revised)
    request["goal"] = "使用黑白灰主题"
    store.set_workflow(session["id"], None)
    assert "工作流已变更" in tool(json.dumps(request))
    assert not manager.list_runs()
    store.set_workflow(session["id"], "heavy")
    started = json.loads(tool(json.dumps(request)))
    assert started["workflow_id"] == store.get(started["session_id"])["workflow_id"] == "heavy"
    assert _wait(manager, started)
    brief = source / "forchat-input" / revised["id"] / "brief.json"
    contents = brief.read_bytes()
    handoff = json.loads(contents)
    assert handoff["goal"] == "使用黑白灰主题"
    assert handoff["message_id"] == revised["id"]
    assert not (source / "forchat-input" / initial["id"]).exists()
    events = list(EventLog.iter_existing(manager.runs_root / started["id"]))
    workspace, = (event for event in events if event["type"] == "workspace_worker")
    created, = (event for event in events if event["type"] == "worker_created")
    assert Path(workspace["path"]) == source
    assert sha256(contents).hexdigest() in created["task"]


def test_dot_selects_and_runs_installed_workflow_and_opens_project_history(tmp_path):
    from forchat.session_http import personal_dispatch_tools

    builtin = tmp_path / "workflows"
    for name in ("previous", "chosen"):
        folder = builtin / name
        folder.mkdir(parents=True)
        (folder / "workflow.json").write_text(json.dumps({
            "name": name, "entry": "lead", "workers": {
                "lead": {"role": "Deliver", "tools": ["report"]},
            },
        }), encoding="utf-8")
    registry = WorkflowRegistry(builtin, tmp_path / "installed", tmp_path / "registry.json")
    store = SessionStore(tmp_path / "sessions")
    session = store.create("Dot", personal=True, workflow_id="previous")
    project = store.create_project("小信")
    other = store.create_project("其他")
    manager = RunManager(tmp_path / "runs", builtin, lambda: FakeProvider(
        lambda _: tool_chunks([("report", {"verdict": "PASS", "summary": "已核对"})])))
    manager.workflow_registry = registry
    from forchat.project_tasks import ProjectTasks
    manager.project_tasks = ProjectTasks(manager, store)
    source = tmp_path / "source"
    source.mkdir()
    manager.project_tasks.bind(project["id"], str(source))
    user = store.add_message(session["id"], "user", "改用 chosen，检查项目并开工。")
    call = personal_dispatch_tools(manager, store, user["id"], "previous")["dot_projects"][1]
    select = {"action": "select_workflow", "workflow_id": "chosen"}
    assert json.loads(call(json.dumps(select)))["workflow_id"] == "chosen"
    assert SessionStore(store.root).get(session["id"])["workflow_id"] == "chosen"
    request = {"action": "maintain", "project_id": project["id"], "goal": "检查项目", "attachment_ids": []}
    started = json.loads(call(json.dumps(request)))
    assert started["workflow_id"] == "chosen" and _wait(manager, started)
    assert json.loads(call(json.dumps(request)))["id"] == started["id"]
    assert call(json.dumps({**request, "workflow_id": "previous"})).startswith("错误")
    history = {"action": "history", "project_id": project["id"]}
    record, = json.loads(call(json.dumps(history)))["runs"]
    assert record["id"] == started["id"] and record["workflowId"] == "chosen"
    detail = json.loads(call(json.dumps({**history, "run_id": started["id"]})))
    assert detail["run"]["id"] == started["id"]
    assert detail["final_report_url"] or detail["reports"]
    assert call(json.dumps({**history, "project_id": other["id"], "run_id": started["id"]})).startswith("错误")
