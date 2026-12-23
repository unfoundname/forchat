"""Run a declared part from a project task without accepting a new project version."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from test_dot_memory_runtime import _local_server
from test_project_tasks import _report, _spawn, _wait

from forchat.primitives import EventLog
from forchat.project_retry import read_attempt, retry_project_run
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.tool_bridge import build


def _post(origin: str, path: str, payload: dict, status: int = 200) -> dict:
    request = Request(origin + path, data=json.dumps(payload).encode("utf-8"),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=7) as response:
        assert response.status == status
        return json.load(response)


@pytest.mark.parametrize("recover", [False, True])
def test_project_task_part_pins_accepted_seed_and_keeps_project_version(tmp_path, monkeypatch, recover):
    monkeypatch.setenv("FORCHAT_PREFLIGHT_BALANCE", "0")
    package = tmp_path / "heavy"
    package.mkdir()
    definition = {
        "name": "heavy", "entry": "lead", "limits": {"shared_workspace": True},
        "parts": {"frontend": {"name": "只运行前端", "entry": "part"}},
        "workers": {
            "lead": {"role": "Coordinate full run.", "tools": ["spawn", "report"],
                     "can_spawn": ["backend", "review"], "required_review": "review"},
            "part": {"role": "Coordinate front-end trial.", "tools": ["spawn", "report"],
                     "can_spawn": ["front", "review"], "required_review": "review"},
            "backend": {"role": "Implement back end.", "tools": ["report"]},
            "front": {"role": "Implement front end.", "tools": ["write_file", "report"]},
            "review": {"role": "Independently review.", "tools": ["run_checks", "report"]},
        },
    }
    (package / "workflow.json").write_text(json.dumps(definition), encoding="utf-8")
    scope = {"checks": [{"script": "verify.py"}], "candidate_files": ["candidate.txt"]}
    review = tool_chunks([("spawn", {"template": "review", "task": "Check candidate.",
                                    "wait": True, "check_scope": scope})])
    checked = tool_chunks([("run_checks", scope),
                           ("report", {"verdict": "PASS", "summary": "Checks passed.",
                                       "include_check_receipt": True})])
    update = tool_chunks([("write_file", {"path": "candidate.txt", "content": "front end updated"})])
    part_steps = [_spawn("front"), review, _report("PASS")]
    front_steps = [update, _report("PASS")]
    respond = TemplateResponder({
        "lead": [review, _report("PASS")], "part": [*part_steps, _report("FAIL"), *part_steps],
        "front": front_steps * 2, "review": [checked] * 3,
    })
    drafted = []

    class Provider(FakeProvider):
        def stream(self, model, messages, tools=None):
            if tools is None:
                drafted.append(json.loads(messages[-1]["content"]))
                yield {"choices": [{"delta": {"content": json.dumps({
                    "status": "ready", "title": "调整前端", "requirements": "只调整已有前端",
                    "acceptance": "原有接口仍然可用", "attachmentIds": [],
                }, ensure_ascii=False)}}]}
                return
            yield from super().stream(model, messages, tools)

    def run_manager():
        return RunManager(tmp_path / "runs", tmp_path, lambda: Provider(respond), external_tools_factory=build)

    manager = run_manager()
    store = SessionStore(tmp_path / ".sessions")
    project_id = store.create_project("只运行前端")["id"]
    session_id = store.create("项目讨论", project_id, "只运行前端", workflow_id="heavy")["id"]
    message = store.add_message(session_id, "user", "只改已有前端，复用后端。")
    source = tmp_path / "source"
    source.mkdir()
    (source / "backend.txt").write_text("accepted backend", encoding="utf-8")
    (source / "candidate.txt").write_text("accepted front end", encoding="utf-8")
    (source / "verify.py").write_text(
        "from pathlib import Path\n"
        "assert Path('backend.txt').read_text() == 'accepted backend'\n"
        "assert Path('candidate.txt').read_text() in {'accepted front end', 'front end updated'}\n",
        encoding="utf-8",
    )
    route = f"/projects/{project_id}"
    with _local_server(manager) as origin:
        tasks = manager.project_tasks
        tasks.bind(project_id, str(source))
        full = tasks.submit(project_id, "Initial version", workflow_id="heavy")
        assert _wait(manager, full)["status"] == "done"
        before, = tasks.versions(project_id)
        assert before["run_id"] == full["id"]
        (source / "backend.txt").write_text("unaccepted later change", encoding="utf-8")
        input_fields = {"sessionId": session_id, "messageId": message["id"], "baseRunId": full["id"]}
        with pytest.raises(HTTPError) as denied:
            _post(origin, f"{route}/task-draft", {**input_fields, "partId": "backend"})
        assert denied.value.code == 400 and not drafted
        draft = _post(origin, f"{route}/task-draft", {**input_fields, "partId": "frontend"})
        option = {"id": "frontend", "name": "只运行前端"}
        assert draft["workflow"]["parts"] == [option]
        assert draft["workflow"]["part"] == option == drafted[0]["workflowPart"]
        payload = {"title": draft["title"], "requirements": draft["requirements"],
                   "acceptance": draft["acceptance"], "source": draft["source"],
                   "baseRunId": full["id"], "requestId": "selected-frontend-123",
                   "workflowId": "heavy", "requireLatestSource": True, "partId": "frontend"}
        with pytest.raises(HTTPError) as denied:
            _post(origin, f"{route}/task-start", {**payload, "partId": "backend"})
        assert denied.value.code == 400
        assert tasks.binding(project_id)["active_run_id"] is None
        if recover:
            monkeypatch.setattr(tasks, "_finish", lambda *args: None)
        partial = _post(origin, f"{route}/task-start", payload, 202)
        assert partial["part_id"] == "frontend"
        assert partial["base_sha256"] == before["accepted_sha256"]
        assert _post(origin, f"{route}/task-start", payload, 202)["id"] == partial["id"]
        with pytest.raises(HTTPError) as denied:
            _post(origin, f"{route}/task-start", {**payload, "partId": None})
        assert denied.value.code == 400
        assert _wait(manager, partial)["status"] == "done"
        if recover:
            directory = tasks._directory(project_id)
            assert tasks._state(directory)["active_run_id"] == partial["id"]

    run = Path(partial["run_dir"])
    snapshot = json.loads((run / "workflow.json").read_text(encoding="utf-8"))
    assert snapshot["entry"] == "part" and set(snapshot["workers"]) == {"part", "front", "review"}
    assert snapshot["workers"]["part"]["required_review"] == "review"
    assert (run / "workspace" / "backend.txt").read_text(encoding="utf-8") == "accepted backend"
    assert (run / "workspace" / "candidate.txt").read_text(encoding="utf-8") == "front end updated"
    assert (run / "report.md").is_file()
    reports = [event for event in EventLog.iter_existing(run) if event["type"] == "report"]
    assert any(event["report"]["verdict"] == "PASS" and event["report"].get("check_receipt")
               for event in reports)
    assert not (run / "project-version.json").exists()

    reopened = run_manager()
    with _local_server(reopened) as origin:
        tasks = reopened.project_tasks
        assert tasks.versions(project_id) == [before]
        binding = tasks.binding(project_id)
        assert binding["accepted_run_id"] == full["id"] and binding["active_run_id"] is None
        attempt = read_attempt(tasks._directory(project_id), project_id, partial["id"])
        assert (attempt["part_id"], attempt["part_name"]) == ("frontend", "只运行前端")
        with urlopen(origin + "/workspace", timeout=7) as response:
            records = json.load(response)["projects"]
        row = next(run for project in records if project["id"] == project_id for run in project["runs"]
                   if run["id"] == partial["id"])
        assert (row["partId"], row["partName"], row["status"]) == ("frontend", "只运行前端", "done")
        if recover:
            failed = _post(origin, f"{route}/task-start", {**payload, "requestId": "failed-frontend-123"}, 202)
            assert _wait(reopened, failed)["status"] == "failed"
            retry = retry_project_run(tasks, project_id, failed["id"], feedback="", request_id="retry-frontend-123")
            assert retry["part_id"] == "frontend" and retry["base_sha256"] == before["accepted_sha256"]
            assert _wait(reopened, retry)["status"] == "done" and tasks.versions(project_id) == [before]
