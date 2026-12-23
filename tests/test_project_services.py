"""Observe actual Windows listeners through the desktop's authenticated HTTP surface."""
from __future__ import annotations

import os
import secrets
import sys
import time

import psutil
import pytest
from test_desktop_authority import service

from forchat import project_services

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell job ownership")
SERVER = """
import socket
import time

tcp = socket.socket()
tcp.bind(("127.0.0.1", 0))
tcp.listen()
udp = socket.socket(type=socket.SOCK_DGRAM)
udp.bind(("127.0.0.1", 0))
time.sleep(90)
"""
LAUNCHER = """
import subprocess
import sys

subprocess.Popen([sys.executable, "listen.py"], stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                 creationflags=subprocess.CREATE_NO_WINDOW)
"""
PYTHON = "'" + sys.executable.replace("'", "''") + "'"


def eventually(fetch, accept, timeout=20, *, interval=.08):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        last = fetch()
        if accept(last):
            return last
        time.sleep(interval)
    pytest.fail(f"last service state: {last!r}")


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    token = secrets.token_hex()
    monkeypatch.setenv("FORCHAT_WORKSPACE_TOKEN", token)
    monkeypatch.setattr(project_services, "SCAN_SECONDS", .18)
    root = tmp_path / "本机项目"
    root.mkdir()
    (root / "listen.py").write_text(SERVER, encoding="utf-8")
    (root / "launch.py").write_text(LAUNCHER, encoding="utf-8")
    with service(tmp_path / "profile") as (api, _):
        project = api("/projects", {"name": "Services", "source": str(root), "mode": "existing"})
        prefix = "/projects/" + project["id"] + "/workspace/"

        def owner(endpoint="services", body=None, **options):
            return api(prefix + endpoint, body, headers={"X-ForChat-Workspace-Token": token}, **options)

        yield api, owner, prefix, token


def test_service_details_require_local_owner(desktop):
    api, owner, prefix, token = desktop
    assert owner()["serviceStatus"]["services"] == []
    api(prefix + "services", expect=403)
    headers = {"X-ForChat-Workspace-Token": token, "Origin": "https://other.invalid"}
    api(prefix + "services", expect=403, headers=headers)
    assert not api("/workspace", headers=headers)["capabilities"].get("projectWorkspace")
    owner(body={"action": "stop", "pid": os.getpid()}, expect=400)


@WINDOWS
def test_detached_listener_marked_but_only_stopped_on_request(desktop, monkeypatch):
    api, owner, prefix, token = desktop
    sid = owner("console")["selected"]
    owner("console", {"id": sid, "action": "run", "command": f"$marker='same'; & {PYTHON} launch.py"})
    # No SSE session or open process page. The launcher exits before we inspect its server.
    def services():
        return owner()["serviceStatus"]["services"]

    service_row, = eventually(services, lambda rows: len(rows) == 1)
    member, = service_row["members"]
    assert service_row["source"] == "terminal"
    assert {port["protocol"] for port in member["ports"]} == {"TCP", "UDP"}
    assert not service_row["longRunning"]
    keys = [service_row["id"]]
    request = {"action": "stopLong", "ids": keys}
    owner(body=request, expect=400)
    headers = {"X-ForChat-Workspace-Token": token}
    other = api("/projects", {"name": "Other"})["id"]
    api(f"/projects/{other}/workspace/services", {"action": "stop", "ids": keys},
        headers=headers, expect=400)
    monkeypatch.setattr(project_services, "LONG_RUNNING_SECONDS", 1)
    eventually(services, lambda rows: rows and rows[0]["longRunning"])
    time.sleep(.5)  # Stay alive across additional background scans.
    assert psutil.pid_exists(member["pid"])
    project = next(p for p in api("/workspace", headers=headers)["projects"]
                   if p["id"] == prefix.split("/")[2])
    assert project["serviceStatus"]["services"][0]["longRunning"]
    owner(body=request)
    eventually(services, lambda rows: not rows)
    # Windows may publish socket closure slightly before it publishes process exit.
    eventually(lambda: psutil.pid_exists(member["pid"]), lambda exists: not exists)
    owner(body=request, expect=400)
    owner("console", {"id": sid, "action": "run", "command": "Write-Output $marker"})
    eventually(lambda: owner("console")["lines"],
               lambda lines: any(line["kind"] == "stdout" and line["text"].strip() == "same"
                                 for line in lines))


@WINDOWS
def test_interrupt_removes_only_the_current_commands_service(desktop):
    _, owner, _, _ = desktop
    sid = owner("console")["selected"]

    def launch(suffix=""):
        return owner("console", {"id": sid, "action": "run", "command": f"& {PYTHON} launch.py" + suffix})

    def listeners():
        return {r["id"] for r in owner()["serviceStatus"]["services"]}

    launch()
    initial = eventually(listeners, lambda keys: len(keys) == 1)
    eventually(lambda: owner("console")["channels"][0], lambda row: row["state"] == "done")
    command = launch("; Start-Sleep -Seconds 60")
    eventually(listeners, lambda keys: len(keys) == 2)
    owner("console", {"action": "interrupt", "id": sid, "generation": command["generation"]})
    eventually(listeners, lambda keys: keys == initial)
    assert owner("console")["channels"][0]["state"] == "stopped"
