"""Local desktop control of a real Worker shell, using the ordinary project HTTP routes."""
from __future__ import annotations

import json
import os
import secrets
import sys
from contextlib import ExitStack
from functools import partial
from types import SimpleNamespace

import psutil
import pytest
from test_desktop_authority import service
from test_project_services import eventually as poll
from test_requirement_driven import FLOW, _responder, _scenario

from forchat import exec as processes
from forchat.isolation import LocalDevelopment, isolation_scope, workspace_scope
from forchat.powershell_session import worker_shell_scope
from forchat.providers import FakeProvider
from forchat.secrets_runtime import secret_scope
from forchat.tools.run_command import run_command

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
eventually = partial(poll, interval=.45)


@pytest.mark.parametrize("owned", [True, False])
def test_wrapped_shell_exit_is_observed_on_the_original_handle(monkeypatch, owned):
    calls = []
    proc = SimpleNamespace(pid=11, _forchat_terminal_pid=None,
                           wait=lambda timeout: calls.append("launcher exited"))

    def open_process(access, inherit, pid):
        assert (access, inherit, pid) == (123, False, 12)
        calls.append("opened")
        return 99

    def wait_driver(handle, milliseconds):
        assert handle == 99 and 0 <= milliseconds <= 2000
        calls.append("driver exited")
        return 0

    api = SimpleNamespace(SYNCHRONIZE=123, OpenProcess=open_process, WaitForSingleObject=wait_driver,
                          CloseHandle=lambda handle: calls.append(("close", handle)))
    monkeypatch.setitem(sys.modules, "_winapi", api)
    monkeypatch.setattr(processes, "owned_process_ids", lambda _: {11, 12} if owned else {11})
    monkeypatch.setattr(processes, "kill_tree", lambda _: calls.append("stop"))
    with ExitStack() as lifetime:
        assert processes.bind_terminal(proc, 12, lifetime) is owned
        # Simulate cancellation before close. The job no longer lists the exiting driver.
        monkeypatch.setattr(processes, "owned_process_ids", lambda _: set())
        processes.stop_terminal(proc, timeout=2)
    if owned:
        assert calls == ["opened", "stop", "launcher exited", "driver exited", ("close", 99)]
    else:
        assert calls == ["opened", ("close", 99), "stop", "launcher exited"]


@pytest.fixture
def live(tmp_path, monkeypatch):
    scripts = _scenario(False)
    scripts["n003-work"][:0] = [
        [("rename", {"name": "读数统计"})],
        [("bash", {"command": "$marker=7; Write-Output ('worker='+$PID); "
          "Start-Sleep -Seconds 30; Write-Output 'not expected'"})],
        [("bash", {"command": "Write-Output ('returned='+$PID+' '+$marker+' '+$env:TERMINAL_QA); "
          "Write-Output (Split-Path -Leaf (Get-Location)); Set-Location .."})],
    ]
    scripts["n004-work"].insert(0, [("bash", {"command": "Write-Output ('peer='+$PID)"})])
    yield from running_project(tmp_path, monkeypatch, scripts)


def running_project(tmp_path, monkeypatch, scripts):
    token = secrets.token_hex()
    monkeypatch.setenv("FORCHAT_WORKSPACE_TOKEN", token)
    provider = FakeProvider(_responder(scripts))
    with service(tmp_path / "data", lambda: provider) as (api, manager):
        directory = tmp_path / "readings"
        directory.mkdir()
        project = api("/projects", {"name": "读数", "source": str(directory), "mode": "existing"})
        prefix = "/projects/" + project["id"]
        session = api("/sessions", {"title": "Readings", "workflow_id": FLOW,
                                    "project_id": project["id"], "project_name": project["name"]})
        message = manager.project_tasks.sessions.add_message(session["id"], "user", "Summarize two readings.")
        run_id = api(prefix + "/task-start", {
            "requestId": "readings-1", "title": "Readings", "requirements": "Summarize two readings.",
            "acceptance": "Show the total", "baseMode": "working-directory",
            "baseRunId": None, "workflowId": FLOW,
            "source": {"sessionId": session["id"], "messageId": message["id"], "attachmentIds": []},
        })["id"]

        def request(path, body=None, **options):
            return api(path, body, headers={"X-ForChat-Workspace-Token": token}, **options)

        console = prefix + "/workspace/console"
        try:
            yield request, console, run_id, provider
        finally:
            if manager._queued_state(run_id):
                manager.stop(run_id)
                eventually(lambda: manager._queued_state(run_id), lambda status: not status)


def channel(request, console, key):
    snapshot = request(console + "?selected=" + key)
    row = next(c for c in snapshot["channels"] if c["id"] == key)
    return row, "".join(line["text"] for line in snapshot["lines"])


def send(request, console, row, action, *, expect=None, **args):
    return request(console, {"action": action, "id": row["id"], "generation": row["generation"], **args},
                   expect=expect)


def take(request, console, run_id):
    def visible():
        return next((row for row in request(console)["channels"]
                     if row.get("worker") == "n003-work" and row.get("canTakeOver")), None)

    row = eventually(visible, bool, timeout=45)
    key = row["id"]
    assert "读数统计" in row["name"] and row["run"] == run_id and row["delivery"] == 1
    row, text = eventually(lambda: channel(request, console, key), lambda pair: "worker=" + str(row["pid"]) in pair[1])
    assert row["state"] == "running" and row["control"] == "worker"
    assert "worker=" + str(row["pid"]) in text
    send(request, console, row, "run", command="'not allowed'", expect=409)
    pending = send(request, console, row, "takeOver")
    assert pending["control"] == "requested"
    send(request, console, pending, "close", expect=409)
    send(request, console, pending, "input", text="not allowed", expect=409)
    cancelled = send(request, console, pending, "release")
    assert cancelled["control"] == "worker"
    pending = send(request, console, cancelled, "takeOver")
    send(request, console, pending, "interrupt")
    held, _ = eventually(lambda: channel(request, console, key), lambda pair: pair[0]["control"] == "operator")
    assert held["pid"] == row["pid"]
    return held


def test_takeover_is_exclusive_and_returns_same_process_and_directory(live):
    request, console, run_id, provider = live
    held = take(request, console, run_id)
    key = held["id"]
    # The sibling must finish while this Worker remains paused.
    eventually(lambda: request(console)["channels"],
               lambda rows: any(r.get("worker") == "n004-work" and r["control"] == "finished" for r in rows))
    manual = send(request, console, held, "run", command=(
        "$marker=49; $env:TERMINAL_QA='中文'; New-Item -ItemType Directory 'local' | Out-Null; "
        "Set-Location local; Write-Host ('manual='+$PID); $r=Read-Host 'input'; Write-Output ('read='+$r)"
    ))
    send(request, console, held, "run", command="'stale'", expect=409)
    send(request, console, manual, "release", expect=409)
    eventually(lambda: channel(request, console, key), lambda pair: "manual=" + str(held["pid"]) in pair[1])
    send(request, console, manual, "input", text="人工输入")
    done, text = eventually(lambda: channel(request, console, key), lambda pair: pair[0]["state"] == "done")
    assert "read=人工输入" in text and done["cwd"].endswith("\\local")
    assert done["pid"] == held["pid"]
    assert "returned=" not in text
    send(request, console, done, "release")
    send(request, console, done, "run", command="'stale'", expect=409)
    ended, text = eventually(lambda: channel(request, console, key),
                             lambda pair: pair[0]["control"] == "finished", timeout=50)
    assert f"returned={held['pid']} 49 中文" in text and "\nlocal\n" in text
    assert not ended["pid"] and not psutil.pid_exists(held["pid"])
    send(request, console, ended, "takeOver", expect=409)
    messages = json.dumps(provider.seen, ensure_ascii=False)
    assert "用户已交还终端" in messages and "人工输入" not in messages and "$marker=49" not in messages
    final = eventually(lambda: request("/runs/" + run_id), lambda r: not r["alive"], timeout=90, interval=1)
    assert final["status"] == "done"
    events = request("/runs/" + run_id + "/graph?timeline=1")["timeline"]
    assert [row["type"] for row in events if row["type"].startswith("worker_terminal_")] == [
        "worker_terminal_taken", "worker_terminal_returned",
    ]
    assert next(row for row in events if row["type"] == "worker_terminal_returned")["manualCommands"] == 1


def test_stopping_run_revokes_operator_and_does_not_close_personal_shell(live):
    request, console, run_id, _ = live
    personal = request(console)["selected"]
    request(console, {"action": "run", "id": personal, "command": "$me=$PID; Write-Host $me"})
    held = take(request, console, run_id)
    other, _ = channel(request, console, personal)
    assert other["pid"] and other["pid"] != held["pid"]
    send(request, console, held, "run", command="Start-Sleep -Seconds 60")
    request("/runs/" + run_id + "/stop", {})
    ended, _ = eventually(lambda: channel(request, console, held["id"]),
                          lambda pair: pair[0]["control"] == "finished")
    assert ended["pid"] is None
    eventually(lambda: psutil.pid_exists(held["pid"]), lambda alive: not alive)
    assert channel(request, console, personal)[0]["pid"] == other["pid"]
    assert psutil.pid_exists(other["pid"])


def test_attached_shell_keeps_worker_stdin_closed_and_protects_secrets(tmp_path, monkeypatch):
    token = secrets.token_hex()
    secret = secrets.token_hex()
    monkeypatch.setenv("FORCHAT_WORKSPACE_TOKEN", token)
    root = tmp_path / "project"
    root.mkdir()
    with service(tmp_path / "data") as (api, manager), workspace_scope(root), isolation_scope(LocalDevelopment()):
        project = api("/projects", {"name": "Terminal", "source": str(root), "mode": "existing"})
        endpoint = "/projects/" + project["id"] + "/workspace/console"
        group = manager.project_workspace.console(project["id"])
        worker = SimpleNamespace(id="n001-work", template="work", task="Build", delivery=1, workspace_path=str(root))

        def bind(shell):
            return group.attach_worker("local", worker, shell)

        def request(path, body=None, **options):
            return api(path, body, headers={"X-ForChat-Workspace-Token": token}, **options)

        with worker_shell_scope(bind=bind):
            assert len(request(endpoint)["channels"]) == 1  # No terminal before the first bash.
            input_cmd = [sys.executable, "-c", "import sys;print('empty=',sys.stdin.read(1)=='')"]
            result = run_command(input_cmd, timeout_seconds=8)
            assert "empty= True" in result
            prior = request(endpoint)["channels"][-1]
            assert prior["canTakeOver"]
        with secret_scope({"WORKER_TEST_SECRET": secret}), worker_shell_scope(bind=bind):
            worker.delivery = 2
            run_command("Write-Output $env:WORKER_TEST_SECRET")
            protected = request(endpoint)["channels"][-1]
            assert not protected["canTakeOver"] and prior["id"] != protected["id"]
            send(request, endpoint, protected, "takeOver", expect=409)
            row, text = channel(request, endpoint, protected["id"])
            assert row["delivery"] == 2 and secret not in text and "redacted" in text
            assert channel(request, endpoint, prior["id"])[0]["control"] == "finished"
