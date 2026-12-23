"""A confirmed task starts from its explicit input and scoped originals."""
from __future__ import annotations

import json
import threading
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from test_project_task_input import _image
from test_project_tasks import _report, _spawn, _wait

from forchat.atomic_file import native_path
from forchat.desktop_workspace import workspace_snapshot
from forchat.project_retry import annotate_project_runs, read_attempt, retry_project_run
from forchat.project_task_draft import project_task_draft
from forchat.project_task_http import _start
from forchat.project_tasks import ProjectTasks
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.run_definition import load_definition
from forchat.server import _make_handler
from forchat.server_manager import RunManager
from forchat.session_store import DOT_SESSION, SessionStore
from forchat.tool_bridge import build


def test_reused_project_session_inherits_started_workflow_until_user_selects(tmp_path, monkeypatch):
    for name in ("project-maintenance", "heavy"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "workflow.json").write_text(json.dumps({"name": name, "entry": "lead", "workers": {
            "lead": {"role": "Coordinate", "tools": ["spawn", "report"], "can_spawn": ["review"], "required_review": "review"},
            "review": {"role": "Review", "tools": ["report"]},
        }}), encoding="utf-8")
    manager = RunManager(tmp_path / "runs", tmp_path, lambda: FakeProvider(lambda _: _report("FAIL")))
    store = SessionStore(tmp_path / "sessions")
    tasks = ProjectTasks(manager, store)
    project = store.create_project("通讯")["id"]
    source = tmp_path / "source"
    source.mkdir()
    tasks.bind(project, str(source))
    first = tasks.submit(project, "先梳理任务", request_id="first")
    _wait(manager, first)
    archive = first["session_id"]
    assert store.get(archive)["workflow_id"] == "project-maintenance"

    def fail_start(*args, **kwargs):
        raise OSError("launch failed")

    with monkeypatch.context() as fault:
        fault.setattr(manager, "start_prepared", fail_start)
        with pytest.raises(OSError, match="launch failed"):
            tasks.submit(project, "改用 Heavy", workflow_id="heavy")
    assert store.get(archive)["workflow_id"] == "project-maintenance"

    second = tasks.submit(project, "按 Heavy 开工", workflow_id="heavy")
    _wait(manager, second)
    assert second["session_id"] == archive
    assert tasks.submit(project, "重复提交首轮请求", request_id="first")["id"] == first["id"]
    greeting = store.add_message(archive, "user", "你好")
    draft = project_task_draft(tasks, project, {"sessionId": archive, "messageId": greeting["id"], "baseRunId": None})
    assert draft["workflow"]["id"] == "heavy"
    assert store.set_workflow(archive, None)
    _wait(manager, tasks.submit(project, "从 Dot 继续 Heavy", workflow_id="heavy"))
    saved = SessionStore(store.root).get(archive)
    assert saved["workflow_id"] is None
    assert saved["run_ids"][:2] == [first["id"], second["id"]]


@pytest.mark.parametrize("legacy_claim", [False, True])
def test_start_confirmed_task_keeps_only_selected_originals(tmp_path, monkeypatch, legacy_claim):
    package = tmp_path / "project-maintenance"
    package.mkdir()
    prompt = package / "prompts" / "lead.md"
    prompt.parent.mkdir()
    prompt.write_text("Coordinate.", encoding="utf-8")
    definition = package / "workflow.json"
    definition.write_text(json.dumps({
        "name": package.name, "entry": "lead", "limits": {"shared_workspace": True},
        "workers": {
            "lead": {"role_file": "prompts/lead.md", "tools": ["spawn", "report"],
                     "can_spawn": ["review"], "required_review": "review"},
            "review": {"role": "Independently review.", "tools": ["report"]},
        },
    }), encoding="utf-8")
    lead_prompts = []

    def respond(messages):
        system = messages[0]["content"]
        if "模板 lead，" in system and not any(message["role"] == "tool" for message in messages):
            lead_prompts.append(system)
            pins = json.loads(system.rsplit("```json\n", 1)[1].split("\n```", 1)[0])
            return tool_chunks([("spawn", {"template": "review", "task": "Verify the frozen task and original.",
                                          "required_inputs": pins, "wait": True})])
        return _report("PASS")

    manager = RunManager(tmp_path / "runs", tmp_path, lambda: FakeProvider(respond), external_tools_factory=build)
    store = SessionStore(tmp_path / ".sessions")
    project = store.create_project("通讯试验")
    foreign = store.create_project("其他项目")
    foreign_session = store.create("另一项目的讨论", foreign["id"], foreign["name"])["id"]
    foreign_message = store.add_message(foreign_session, "user", "另一项目的方案")
    store.create("个人入口", personal=True)
    original = _image()
    old = store.add_message(DOT_SESSION, "user", "作废方案：红色界面", [original, _image()])
    selected = store.add_message(DOT_SESSION, "user", "确定使用蓝色界面。")
    late = store.add_message(DOT_SESSION, "user", "后续提议", [_image()])
    asset, unused = old["attachments"]

    handler = _make_handler(manager)
    working = tmp_path / "workspace"
    working.mkdir()
    tasks = manager.project_tasks
    tasks.bind(project["id"], str(working))
    payload = {"title": "登录界面", "requirements": "改为蓝色界面", "acceptance": "两账号能登录",
               "requestId": "local-confirmation-1234", "baseRunId": None,
               "source": {"sessionId": DOT_SESSION, "messageId": selected["id"],
                          "attachmentIds": [asset["id"]]}}

    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/projects/{project['id']}/task-start"

        def submit(data, headers=None):
            request = Request(url, data=json.dumps(data).encode("utf-8"),
                              headers={"Content-Type": "application/json", **(headers or {})})
            with urlopen(request, timeout=5) as response:
                assert response.status == 202
                return json.load(response)

        try:
            with pytest.raises(HTTPError) as blocked:
                submit(payload, {"Origin": "https://example.invalid"})
            assert blocked.value.code == 403
            assert blocked.value.headers["Connection"] == "close"
            for announced_length in (1, 1_000_000):
                # A rejected client may leave a large or incomplete body unsent.
                with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=1)) as connection:
                    connection.putrequest("POST", f"/projects/{project['id']}/task-start")
                    connection.putheader("Origin", "https://example.invalid")
                    connection.putheader("Content-Length", str(announced_length))
                    connection.endheaders()
                    with connection.getresponse() as response:
                        assert response.status == 403
                        assert json.load(response) == {"error": "跨站请求不能提交项目任务"}
            assert manager.list_runs() == []
            with pytest.raises(HTTPError) as incomplete:
                submit({**payload, "acceptance": ""})
            assert incomplete.value.code == 400
            with pytest.raises(HTTPError) as foreign_source:
                submit({**payload, "source": {"sessionId": foreign_session, "messageId": foreign_message["id"],
                                              "attachmentIds": []}})
            assert foreign_source.value.code == 404
            with pytest.raises(HTTPError) as out_of_scope:
                submit({**payload, "source": {**payload["source"], "attachmentIds": [late["attachments"][0]["id"]]}})
            assert out_of_scope.value.code == 400
            with pytest.raises(HTTPError) as stale_draft:
                submit({**payload, "requireLatestSource": True})
            assert stale_draft.value.code == 400

            def interrupted_before_snapshot(*args, **kwargs):
                raise KeyboardInterrupt("simulated host interruption")

            with monkeypatch.context() as fault:
                fault.setattr(manager, "start_prepared", interrupted_before_snapshot)
                with pytest.raises(KeyboardInterrupt, match="host interruption"):
                    _start(tasks, project["id"], payload)
            directory = tasks._directory(project["id"])
            reservation_id = tasks._state(directory)["active_run_id"]
            run_dir = manager.runs_root / reservation_id
            assert not run_dir.exists()
            if legacy_claim:
                attempt = read_attempt(directory, project["id"], reservation_id)
                attempt.pop("workflow_sha256")
                (directory / "attempts" / f"{reservation_id}.json").write_text(
                    json.dumps(attempt, ensure_ascii=False), encoding="utf-8",
                )
            else:
                prompt.write_text("A different coordination prompt.", encoding="utf-8")
                with pytest.raises(HTTPError) as changed_prompt:
                    submit(payload)
                assert changed_prompt.value.code == 400
                assert "工作流内容已变化" in json.load(changed_prompt.value)["error"]
                prompt.write_text("Coordinate.", encoding="utf-8")
                original_definition = definition.read_bytes()
                revised_definition = json.loads(original_definition)
                revised_definition["version"] = 2
                definition.write_text(json.dumps(revised_definition), encoding="utf-8")
                with pytest.raises(HTTPError) as changed_version:
                    submit(payload)
                assert changed_version.value.code == 400
                definition.write_bytes(original_definition)
            with pytest.raises(HTTPError) as changed_goal:
                submit({**payload, "requirements": "改为绿色界面"})
            assert changed_goal.value.code == 400
            changed_file = working / "new-input.txt"
            changed_file.write_text("new source contents", encoding="utf-8")
            with pytest.raises(HTTPError) as changed_base:
                submit(payload)
            assert changed_base.value.code == 400
            changed_file.unlink()
            # A partially created run must stay interrupted, even with no event log yet.
            run_dir.mkdir(parents=True)
            assert submit(payload)["status"] == "interrupted"
            run_dir.rmdir()

            start_prepared = manager.start_prepared

            def edit_package_after_admission(*args, **kwargs):
                prompt.write_text("A later, unconfirmed prompt.", encoding="utf-8")
                return start_prepared(*args, **kwargs)

            with monkeypatch.context() as during_start:
                during_start.setattr(manager, "start_prepared", edit_package_after_admission)
                run = submit(payload)
            assert run["id"] == reservation_id and run["status"] in ("queued", "running")
            assert submit(payload)["id"] == run["id"]
            assert _wait(manager, run)["status"] == "done"
            assert tasks.binding(project["id"])["accepted_run_id"] == run["id"]
            lead_prompt, = lead_prompts
            assert "Coordinate." in lead_prompt and "unconfirmed prompt" not in lead_prompt
            snapshot = load_definition(run_dir / "workflow.json")
            assert snapshot.workers["lead"].role == "Coordinate."
            check = json.dumps(snapshot.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            assert sha256(check.encode()).hexdigest() == read_attempt(directory, project["id"], run["id"])["workflow_sha256"]
            seed = Path(run["run_dir"]) / "workspace"
            folder = Path(native_path(seed / "forchat-input" / f"task-{payload['requestId']}"))
            brief = json.loads((folder / "brief.json").read_text(encoding="utf-8"))
            assert brief["goal"] == "最终要求\n改为蓝色界面\n\n验收条件\n两账号能登录"
            assert brief["message_id"] == selected["id"]
            assert (folder / f"{asset['id']}.png").read_bytes() == original.content
            assert not (folder / f"{unused['id']}.png").exists()
            assert read_attempt(tasks._directory(project["id"]), project["id"], run["id"])["task_input"]["acceptance"] == "两账号能登录"
            prompt.write_text("Revised after completed acceptance.", encoding="utf-8")
            assert submit(payload)["id"] == run["id"]
        finally:
            server.shutdown()
            thread.join(timeout=3)
            handler.stop_triggers()


@pytest.mark.parametrize("legacy_attempt", [False, True], ids=["recorded-base", "legacy-request-base"])
def test_heavy_confirmation_and_retry_keep_project_version_gate(tmp_path, monkeypatch, legacy_attempt):
    monkeypatch.setenv("FORCHAT_PREFLIGHT_BALANCE", "0")
    package = tmp_path / "heavy"
    package.mkdir()
    definition = {
        "name": "heavy", "entry": "lead", "limits": {"shared_workspace": True},
        "workers": {
            "lead": {"role": "Coordinate.", "tools": ["spawn", "report"],
                     "can_spawn": ["review"]},
            "review": {"role_file": "review.md", "tools": ["run_checks", "report"]},
        },
    }
    review_prompt = package / "review.md"
    approved_review = "Independently review."
    review_prompt.write_text(approved_review, encoding="utf-8")
    workflow = package / "workflow.json"
    workflow.write_text(json.dumps(definition), encoding="utf-8")
    scope = {"checks": [{"script": "verify.py"}], "candidate_files": ["candidate.txt"]}
    checked_spawn = tool_chunks([("spawn", {"template": "review", "task": "Check the final candidate.",
                                             "wait": True, "check_scope": scope})])
    checked_report = tool_chunks([("run_checks", scope),
                                   ("report", {"verdict": "PASS", "summary": "Candidate checked.",
                                               "include_check_receipt": True})])
    responses = TemplateResponder({
        "lead": [_spawn("review"), _report("PASS"), checked_spawn, _report("PASS"), checked_spawn, _report("PASS")],
        "review": [_report("PASS"), checked_report, checked_report],
    })
    manager = RunManager(tmp_path / "runs", tmp_path, lambda: FakeProvider(responses), external_tools_factory=build)
    store = SessionStore(tmp_path / ".sessions")
    project_id = store.create_project("独立验收试验")["id"]
    session_id = store.create("本轮开发", project_id, "独立验收试验")["id"]
    turn = store.add_message(session_id, "user", "本轮调整聊天页")
    handler = _make_handler(manager)
    tasks = manager.project_tasks
    source = tmp_path / "source"
    source.mkdir()
    (source / "candidate.txt").write_text("candidate", encoding="utf-8")
    (source / "verify.py").write_text(
        "from pathlib import Path\nassert Path('candidate.txt').read_text() == 'candidate'\n", encoding="utf-8",
    )
    tasks.bind(project_id, str(source))
    payload = {"title": "调整聊天页", "requirements": "调整聊天页", "acceptance": "通过候选检查",
               "requestId": "heavy-confirmation-1234", "baseRunId": None, "requireLatestSource": True,
               "workflowId": "heavy", "source": {"sessionId": session_id, "messageId": turn["id"], "attachmentIds": []}}
    try:
        with pytest.raises(ValueError, match="会话的工作流已变更"):
            _start(tasks, project_id, payload)
        assert tasks.sessions.set_workflow(session_id, "heavy")
        with pytest.raises(ValueError, match="缺少独立验收门禁"):
            _start(tasks, project_id, payload)
        definition["workers"]["lead"]["required_review"] = "review"
        workflow.write_text(json.dumps(definition), encoding="utf-8")

        def rejection_unavailable(*args):
            raise OSError("the run rejection could not be saved")

        with monkeypatch.context() as fault:
            fault.setattr("forchat.project_tasks.record_rejection", rejection_unavailable)
            failed = _start(tasks, project_id, payload)
            assert failed["id"].startswith("project-maintenance-") and failed["workflow_id"] == "heavy"
            assert _start(tasks, project_id, payload)["id"] == failed["id"]
            _wait(manager, failed)
            directory = tasks._directory(project_id)
            assert tasks._state(directory)["active_run_id"] == failed["id"]
            assert "rejection" not in read_attempt(directory, project_id, failed["id"])
        tasks = ProjectTasks(manager, SessionStore(tasks.sessions.root))
        assert tasks.versions(project_id) == []
        assert "独立检查回执" in tasks.binding(project_id)["last_rejection"]["reason"]
        assert "独立检查回执" in read_attempt(directory, project_id, failed["id"])["rejection"]

        def project_runs():
            record = next(row for row in workspace_snapshot(tasks.sessions, manager)["projects"] if row["id"] == project_id)
            annotate_project_runs(tasks, record, tasks.binding(project_id))
            return {run["id"]: run for run in record["runs"]}

        assert project_runs()[failed["id"]]["canRetry"]
        assert tasks.sessions.set_workflow(session_id, None)
        assert tasks.sessions.remove(session_id)
        attempt = read_attempt(directory, project_id, failed["id"])
        assert attempt["base_sha256"] == failed["base_sha256"]
        if legacy_attempt:
            attempt.pop("base_sha256")
            (directory / "attempts" / f"{failed['id']}.json").write_text(json.dumps(attempt), encoding="utf-8")
        earlier_runs = set(project_runs())
        unrelated_file = source / "other-input.txt"
        unrelated_file.write_text("Working directory changed after the first attempt.\n", encoding="utf-8")
        with pytest.raises(ValueError, match="起始工作目录已变化"):
            retry_project_run(tasks, project_id, failed["id"], feedback="", request_id="heavy-changed-1234")
        assert set(project_runs()) == earlier_runs
        unrelated_file.unlink()
        review_prompt.write_text("Check the revised review criteria.", encoding="utf-8")
        with pytest.raises(ValueError, match="工作流内容已变化"):
            retry_project_run(tasks, project_id, failed["id"], feedback="", request_id="heavy-changed-workflow")
        assert set(project_runs()) == earlier_runs
        review_prompt.write_text(approved_review, encoding="utf-8")
        finish = tasks._finish

        def change_verifier(project, run):
            (run / "workspace" / "verify.py").write_text("# Replaced after approval\n", encoding="utf-8")
            finish(project, run)

        with monkeypatch.context() as changed:
            changed.setattr(tasks, "_finish", change_verifier)
            stale = retry_project_run(tasks, project_id, failed["id"], feedback="", request_id="heavy-stale-1234")
            assert _wait(manager, stale)["status"] == "done"  # The host must still verify what it freezes.
            assert tasks.versions(project_id) == []
            assert "验收基准" in tasks.binding(project_id)["last_rejection"]["reason"]

        recovered = retry_project_run(tasks, project_id, failed["id"], feedback="", request_id="heavy-retry-1234")
        assert recovered["workflow_id"] == "heavy"
        _wait(manager, recovered)
        brief_path = Path(recovered["run_dir"]) / "workspace" / "forchat-input" / "retry-heavy-retry-1234" / "brief.json"
        brief = json.loads(brief_path.read_text(encoding="utf-8"))
        assert brief["session_id"] == session_id and brief["message_id"] == turn["id"]
        assert brief["attachments"] == [] and "通过候选检查" in brief["goal"]
        version, = tasks.versions(project_id)
        assert version["run_id"] == recovered["id"]
        runs = project_runs()
        assert {run["workflowId"] for run in runs.values()} == {"heavy"}
        assert not runs[failed["id"]]["canRetry"]
        assert runs[failed["id"]]["status"] == "rejected"
        assert "独立检查回执" in runs[failed["id"]]["failureReason"]
        review_prompt.write_text("Change review after the replacement run.", encoding="utf-8")
        assert retry_project_run(tasks, project_id, failed["id"], feedback="", request_id="heavy-retry-1234")["id"] == recovered["id"]
    finally:
        handler.stop_triggers()
