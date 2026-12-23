"""Exercise a Worker with a real terminal. No test controls the thread that runs its command."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from forchat.isolation import LocalDevelopment
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build


def _run(project, respond):
    tools = build()
    wf = WorkflowDef.from_dict(
        {
            "name": "background",
            "entry": "work",
            "limits": {"shared_workspace": True, "max_concurrent": 1},
            "workers": {
                "work": {
                    "role": "test",
                    "tools": ["bash", "wait", "report", "read"],
                    "max_rounds": 8,
                    "explicit_tools": True,
                }
            },
        },
        project,
        known_tools=set(tools),
    )
    runtime = Runtime(
        wf,
        FakeProvider(respond),
        project.parent / "run",
        workspace=RunWorkspace.at(project),
        isolation=LocalDevelopment(),
        external_tools=tools,
    )
    try:
        runtime.start("Verify command lifecycle")
        assert not runtime.log.query(type="worker_error"), runtime.log.query(type="worker_error")
        return runtime
    finally:
        runtime.log.close()


def _send(name, **args):
    return tool_chunks([(name, args)])


def _tools(messages):
    return [m["content"] for m in messages if m["role"] == "tool"]


def test_worker_can_work_between_shell_commands_and_receive_real_status_once(tmp_path):
    project = tmp_path / "work"
    project.mkdir()
    (project / "check.py").write_text(
        "from pathlib import Path\nimport time,sys\nfor _ in range(150):\n"
        " if Path('ready').exists():print('REAL_RESULT');sys.exit(3)\n time.sleep(.05)\nsys.exit(1)\n",
        encoding="utf8",
    )
    observed = []

    def respond(messages):
        tools = _tools(messages)
        if not tools:
            return _send("bash", command=["python", "check.py"], background=True)
        if len(tools) == 1:
            return _send("bash", command=["python", "-c", "from pathlib import Path;Path('ready').touch()"])
        if len(tools) == 2:
            match = re.search(r"job-[a-f\d]+", tools[0])
            if match:
                return _send("wait", job_ids=[match.group()], timeout_seconds=10)
        observed.append(str(messages))
        return _send("report", verdict="PASS", summary="Checked negative exit")

    rt = _run(project, respond)
    assert observed[0].count("REAL_RESULT") == 1
    (started,) = rt.log.query(type="background_started")
    (finished,) = rt.log.query(type="background_finished")
    assert finished["job_id"] == started["job_id"] and finished["status"] == "failed"
    calls = [e for e in rt.log.iter_events("tools") if e["type"] == "tool_result" and e["tool"] == "bash"]
    assert len(calls) == 2 and calls[-1]["value"]["exit_code"] == 3
    assert calls[-1]["tool_execution"] == "ok" and calls[-1]["action_result"] == "command_failed"
    assert calls[0]["ts"] < calls[1]["ts"]
    assert calls[-1]["job_id"] == started["job_id"]


@pytest.mark.parametrize("cancel", [True, False])
def test_cancel_and_scope_exit_leave_no_job_or_child_running(tmp_path, cancel):
    project = tmp_path / "work"
    project.mkdir()

    def respond(messages):
        tools = _tools(messages)
        if not tools:
            return _send("bash", command=["python", "-c", "import time;time.sleep(10)"], background=True)
        match = re.search(r"job-[a-f\d]+", tools[0])
        if cancel and len(tools) == 1 and match:
            return _send("wait", job_ids=[match.group()], cancel=True)
        return _send("report", verdict="FAIL", summary="Stop owned process")

    rt = _run(project, respond)
    (start,) = rt.log.query(type="background_started")
    (end,) = rt.log.query(type="background_finished")
    assert end["status"] == "cancelled" and end["ts"] - start["ts"] < 7
    assert end["ts"] <= rt.log.query(type="worker_services_released")[0]["ts"]
    if cancel:
        (call,) = [e for e in rt.log.query(type="tool_result") if e["tool"]=="bash"]
        assert call["tool_execution"]=="ok" and call["action_result"]=="cancelled"
        assert not call.get("passed")


def test_followup_can_inspect_its_completed_job_without_rerunning_or_controlling_it(tmp_path):
    tools = build()
    flow = WorkflowDef.from_dict({"name":"jobs","entry":"root","limits":{"shared_workspace":True},
        "workers":{"root":{"role":"Lead","tools":["spawn","send_worker","wait_workers","report"],
                           "can_spawn":["child"]},
                   "child":{"role":"Check","tools":["bash","wait","report"],"explicit_tools":True}}},
        tmp_path,known_tools=set(tools))
    lead = iter([_send("spawn",template="child",task="test",wait=True),
                 _send("send_worker",worker_id="n002-child",message="Check the prior exit status"),
                 _send("wait_workers",worker_ids=["n002-child"]),_send("report",summary="ok",verdict="PASS")])
    sequence = iter(["run","wait","finish","read","cancel","other","finish"])

    def respond(messages):
        if "n001-root" in messages[0]["content"].split("你的 worker id 是 ")[-1].splitlines()[0]:
            return next(lead)
        action = next(sequence)
        if action == "run":
            return _send("bash",command=["python","-c","import sys; sys.exit(4)"],background=True)
        if action == "finish":
            return _send("report",verdict="PASS",summary="confirmed")
        key = re.search("job-[a-f0-9]+",_tools(messages)[0]).group()
        return _send("wait",job_ids=["job-does-not-exist" if action=="other" else key],cancel=action=="cancel")

    rt=Runtime(flow,FakeProvider(respond),tmp_path/"run",workspace=RunWorkspace.at(tmp_path/"project"),
               isolation=LocalDevelopment(),external_tools=tools)
    try:
        rt.start("handover")
        assert not rt.log.query(type="worker_error")
        assert len(rt.log.query(type="background_started"))==1
        read,cancel,other=[r for r in rt.log.iter_events("tools") if r["type"]=="tool_result" and
                           r["worker_id"]=="n002-child" and r["delivery"]==2 and r["tool"]=="wait"]
        assert read["value"]["jobs"][0]["exit_code"]==4
        assert read["value"]["jobs"][0]["delivery"]==1 and "历史" in read["result"]
        assert cancel["result"].startswith("错误") and other["result"].startswith("错误")
    finally:
        rt.log.close()


@pytest.mark.skipif(os.name != "nt", reason="PowerShell snapshot")
def test_background_inherits_current_directory_and_environment_but_does_not_mutate_them(tmp_path):
    project = tmp_path / "work"
    (project / "child").mkdir(parents=True)

    def respond(messages):
        tools = _tools(messages)
        if not tools:
            return _send("bash", command="Set-Location child; $env:BRANCH_VAR='old'")
        if len(tools) == 1:
            return _send("bash", command="$pwd.Path; $env:BRANCH_VAR; $env:BRANCH_VAR='other'", background=True)
        if len(tools) == 2:
            return _send("wait")
        if len(tools) == 3:
            return _send("bash", command="$env:BRANCH_VAR")
        return _send("report", verdict="PASS", summary="Done")

    rt = _run(project, respond)
    commands = [e for e in rt.log.iter_events("tools") if e["type"] == "tool_result" and e["tool"] == "bash"]
    bg = next(e for e in commands if e.get("job_id"))
    assert Path(bg["value"]["cwd"]) == project / "child"
    assert bg["value"]["stdout"].strip().endswith("old")
    assert commands[-1]["value"]["stdout"].strip() == "old"


def test_pending_background_commands_keep_their_receipts_without_stealing_foreground_time():
    from forchat.run_activity import active_call, blank_activity, observe_activity

    state = blank_activity()
    for when, kind, fields in [
        (1, "worker_created", {"template": "work"}),
        (2, "worker_started", {}),
        (
            3,
            "tool_call",
            {
                "tool_call_id": "x",
                "tool": "bash",
                "arguments": {"command": ["npm", "test"], "background": True},
            },
        ),
        (4, "background_started", {"tool_call_id": "x", "job_id": "job-123"}),
        (5, "round_start", {"round": 2}),
    ]:
        observe_activity(state, dict(type=kind, worker_id="w", delivery=1, ts=when, **fields))
    assert state["rows"]["w"]["phase"] == "model"
    assert not active_call(state["rows"]["w"])
    assert state["rows"]["w"]["open"]
