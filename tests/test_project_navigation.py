"""Project repair repeats approved inputs across a failed gate, and archive is reversible."""
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from test_project_tasks import _edit, _report, _spawn, _wait

from forchat import project_tasks
from forchat.atomic_file import native_path
from forchat.project_task_input import freeze_task_input
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.server import _make_handler
from forchat.server_manager import RunManager
from forchat.session_attachments import AttachmentInput, attachment_path
from forchat.session_store import DOT_SESSION, SessionStore
from forchat.tool_bridge import build


@pytest.mark.parametrize("archive_rejected", [False, True], ids=["failed-review", "rejected-archive"])
def test_project_repair_preserves_approved_attachment_and_history(tmp_path, monkeypatch, archive_rejected):
    package = tmp_path / "project-maintenance"
    package.mkdir()
    (package / "workflow.json").write_text(json.dumps({
        "name": package.name, "entry": "lead", "limits": {"shared_workspace": True},
        "workers": {
            "lead": {"role": "Coordinate.", "tools": ["spawn", "report"],
                     "can_spawn": ["execute", "review"], "required_review": "review"},
            "execute": {"role": "Edit.", "tools": ["edit_file", "report"]},
            "review": {"role": "Review.", "tools": ["run_checks", "report"]},
        },
    }), encoding="utf-8")
    source = tmp_path / "library"
    source.mkdir()
    (source / "reading.txt").write_text("original", encoding="utf-8")
    (source / "verify.py").write_text(
        "from pathlib import Path\nassert Path('reading.txt').read_text() == 'rejected'\n", encoding="utf-8",
    )
    scope = {"checks": [{"script": "verify.py"}], "candidate_files": ["reading.txt"]}
    checked_spawn = tool_chunks([("spawn", {"template": "review", "task": "Check the candidate.",
                                             "wait": True, "check_scope": scope})])
    checked_report = tool_chunks([("run_checks", scope),
                                  ("report", {"verdict": "PASS", "summary": "Checked.",
                                              "include_check_receipt": True})])
    runs = [("PASS", _spawn("review")),
            ("PASS", checked_spawn) if archive_rejected else ("FAIL", _spawn("review")),
            ("PASS", _spawn("review")),
            ("PASS", _spawn("review"))]
    responses = TemplateResponder({
        "lead": [item for verdict, review in runs for item in (_spawn("execute"), review, _report(verdict))],
        "execute": [_edit("original", "accepted"), _report("PASS"), _edit("accepted", "rejected"),
                    _report("PASS"), _edit("accepted", "newer version"), _report("PASS"),
                    _edit("accepted", "repaired"), _report("PASS")],
        "review": [_report("PASS"), checked_report if archive_rejected else _report("FAIL"),
                   _report("PASS"), _report("PASS")],
    })
    manager = RunManager(tmp_path / "runs", tmp_path, lambda: FakeProvider(responses), external_tools_factory=build)
    store = SessionStore(tmp_path / ".sessions")
    project = store.create_project("原项目")
    other = store.create_project("另一项目")
    store.create("个人入口", personal=True)
    source_attachment = b"approved original input"
    message = store.add_message(DOT_SESSION, "user", "请按这个附件执行", [
        AttachmentInput("text", "approved.txt", source_attachment),
    ])
    [attachment] = store.get(DOT_SESSION)["messages"][0]["attachments"]
    handler = _make_handler(manager)
    tasks = manager.project_tasks
    tasks.bind(project["id"], str(source))
    first = tasks.submit(project["id"], "建立基线")
    _wait(manager, first)
    write = project_tasks._write

    def binding_unavailable(path, state):
        if path.name == "binding.json" and state.get("accepted_run_id") not in (None, first["id"]):
            raise OSError("Project registration temporarily unavailable")
        write(path, state)

    with monkeypatch.context() as fault:
        if archive_rejected:
            fault.setattr(project_tasks, "_write", binding_unavailable)
        failed = tasks.submit(
            project["id"], "附件中的更新要求", request_id=message["id"] if archive_rejected else None,
            base_run_id=first["id"],
            task_input={"session_id": DOT_SESSION, "message_id": message["id"], "attachment_ids": [attachment["id"]]},
            prepare=lambda seed: freeze_task_input(tasks.sessions, DOT_SESSION, message["id"], "附件中的更新要求", seed,
                                                    attachment_ids=[attachment["id"]]),
        )
        _wait(manager, failed)
        if archive_rejected:
            assert tasks.binding(project["id"])["accepted_run_id"] == first["id"]
            assert (Path(failed["run_dir"]) / "project-version.json").is_file()
            report = tasks._directory(project["id"]) / "evidence" / failed["id"] / "report.md"
            report.write_bytes(b"archive no longer matches the verified proof")
    if archive_rejected:
        tasks._archive_retry_at.pop(failed["id"], None)
        binding = tasks.binding(project["id"])
        assert binding["active_run_id"] is None
        assert binding["last_rejection"] == {"run_id": failed["id"], "reason": "待登记版本的归档文件哈希不匹配"}
        attempt_path = tasks._directory(project["id"]) / "attempts" / f"{failed['id']}.json"
        legacy_attempt = json.loads(attempt_path.read_text(encoding="utf-8"))
        legacy_attempt.pop("base_run_id", None)
        legacy_attempt["pinned_base"].pop("base_run_id", None)
        legacy_attempt.pop("workflow_sha256", None)
        attempt_path.write_text(json.dumps(legacy_attempt), encoding="utf-8")
    assert failed["base_run_id"] == first["id"]
    newer = tasks.submit(project["id"], "稍后提交的另一项任务")
    assert _wait(manager, newer)["status"] == "done"
    assert tasks.binding(project["id"])["accepted_run_id"] == newer["id"]
    failed_attachment = (Path(failed["run_dir"]) / "workspace" / "forchat-input" / message["id"]
                         / f"{attachment['id']}.txt")
    Path(native_path(failed_attachment)).write_bytes(b"candidate was modified after dispatch")
    later = tasks.sessions.add_message(DOT_SESSION, "user", "下次再改另一项", [
        AttachmentInput("text", "another-task.txt", b"later requirement"),
    ])
    attachment_path(tasks.sessions.root, later["attachments"][0]["id"]).unlink()

    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"

        def call(route, payload=None, headers=None):
            body = json.dumps(payload).encode("utf-8") if payload is not None else None
            request = Request(origin + route, data=body, headers={"Content-Type": "application/json", **(headers or {})})
            with urlopen(request, timeout=10) as response:
                return json.load(response)

        doc = f"/projects/{project['id']}"
        retry_suffix = f"/runs/{failed['id']}/retry"
        data = {"feedback": "纠正验收失败项", "requestId": "repair-request-1234"}

        def workspace_project():
            return next(item for item in call("/workspace")["projects"] if item["id"] == project["id"])

        try:
            assert call(doc + "/navigation", {"action": "rename", "name": "新项目"})["name"] == "新项目"
            assert call(doc + "/navigation", {"action": "pin"})["pinned"]
            assert call(doc + "/navigation", {"action": "archive"})["archived"]
            archived = workspace_project()
            assert archived["pinned"] and archived["archived"] and len(archived["runs"]) == 3
            failed_record = next(item for item in archived["runs"] if item["id"] == failed["id"])
            assert failed_record["canRetry"] and failed_record["failureReason"]
            assert SessionStore(tmp_path / ".sessions").get(first["session_id"])["project_name"] == "新项目"
            with pytest.raises(HTTPError) as archived_denied:
                call(doc + retry_suffix, data)
            assert archived_denied.value.code == 409
            assert not call(doc + "/navigation", {"action": "restore"})["archived"]

            with pytest.raises(HTTPError) as foreign:
                call(f"/projects/{other['id']}" + retry_suffix, data)
            assert foreign.value.code == 404
            with pytest.raises(HTTPError) as cross_site:
                call(doc + retry_suffix, data, {"Origin": "https://example.invalid"})
            assert cross_site.value.code == 403
            with pytest.raises(HTTPError) as accepted:
                call(doc + f"/runs/{first['id']}/retry", data)
            assert accepted.value.code == 409

            saved_attachment = attachment_path(tasks.sessions.root, attachment["id"])
            saved_attachment.write_bytes(b"different original under the same ID")
            try:
                with pytest.raises(HTTPError) as changed:
                    call(doc + retry_suffix, data)
                assert changed.value.code == 409
                assert "原始会话附件已变化" in json.load(changed.value)["error"]
                assert len(workspace_project()["runs"]) == 3
            finally:
                saved_attachment.write_bytes(source_attachment)

            retried = call(doc + retry_suffix, data)
            assert retried["retry_of"] == failed["id"] and retried["base_run_id"] == first["id"]
            assert call(doc + retry_suffix, data)["id"] == retried["id"]
            assert _wait(manager, retried)["status"] == "done"
            assert tasks.binding(project["id"])["accepted_run_id"] == retried["id"]
            history = tasks.versions(project["id"])
            assert [item["run_id"] for item in history] == [first["id"], newer["id"], retried["id"]]
            assert history[-1]["base_run_id"] == first["id"]
            repaired = Path(native_path(Path(retried["run_dir"]) / "workspace"))
            assert (repaired / "reading.txt").read_text(encoding="utf-8") == "repaired"
            [handoff] = list((repaired / "forchat-input").glob("retry-*/brief.json"))
            assert (handoff.parent / f"{attachment['id']}.txt").read_bytes() == source_attachment
            brief = json.loads(handoff.read_text(encoding="utf-8"))
            assert "纠正验收失败项" in brief["goal"] and "下次再改另一项" not in brief["goal"]
            assert [item["id"] for item in brief["attachments"]] == [attachment["id"]]
            history = {item["id"]: item for item in workspace_project()["runs"]}
            assert history[retried["id"]]["retryOf"] == failed["id"]
            assert history[failed["id"]]["failureReason"]
        finally:
            server.shutdown()
            thread.join(timeout=3)
            handler.stop_triggers()
