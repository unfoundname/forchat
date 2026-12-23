"""An exhausted model account is a resumable interruption, not a new project or a passing verdict."""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest
from test_requirement_driven import FLOW, WORKFLOWS, _dispatch, _report, _scope, _write_and_commit

from forchat import api_balance
from forchat.primitives import EventLog
from forchat.primitives.runtime_errors import ModelStreamError
from forchat.project_task_http import _start
from forchat.project_tasks import ProjectTasks
from forchat.providers import FakeProvider, tool_chunks
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.tool_bridge import build
from forchat.workflow_registry import WorkflowRegistry


def _finish(manager, key, tasks, pid):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        status = manager.status(key) or {}
        if (
            status.get("finished")
            and not status.get("alive")
            and not tasks._state(tasks._directory(pid)).get("active_run_id")
        ):
            return status
        time.sleep(0.05)
    raise AssertionError(manager.status(key))


@pytest.mark.parametrize("outage", ["balance", "network"])
def test_resume_same_owners_after_model_error_then_review_and_accept(tmp_path, monkeypatch, outage):
    paid = False
    monkeypatch.setattr(api_balance, "api_balance", lambda: (paid, "test service"))
    result = _report("result")
    check = ("run_checks", {"check_scope": _scope("result", "result.txt")})
    scripts = {
        "n001-root": [
            [("dispatch", {"mode": "develop", "children": [_dispatch("result")], "wait": True})],
            None,
            [("wait", {"until": "all"})],
            [check],
            [
                (
                    "dispatch",
                    {"children": [{"template": "reviewer", "task": "Independent review"}], "wait": True},
                )
            ],
            [result],
        ],
        "n002-work": [
            [("board", {"action": "claim", "choices": ["result"]})],
            None,
            _write_and_commit(
                "result",
                {
                    "test_result.py": "from pathlib import Path\nassert Path('result.txt').read_text()=='ok'\n",
                    "result.txt": "ok",
                },
            ),
            [check],
            [result],
        ],
        "n003-reviewer": [[("run_checks", {})], [result]],
    }

    late_notice = "Late notice from the original owner"

    def respond(messages):
        who = re.search(r"你的 worker id 是 (n\d+-\w+)", messages[0]["content"])[1]
        steps = scripts[who].pop(0)
        if steps is None:
            if who == "n001-root":
                # The child reports the outage while the parent is already making
                # a provider request. Its mailbox cursor cannot have advanced yet.
                runtime = next(iter(manager._runtimes.values()))
                runtime._queue_input(runtime.workers[who], late_notice, sender="n002-work")
            if outage == "network":
                # The exact class name and message from historical transport failures.
                raise ModelStreamError("APIConnectionError: Connection error.")
            raise ModelStreamError("APIStatusError: Error code: 402 - Insufficient Balance (request_id: test)")
        return tool_chunks(steps)

    provider = FakeProvider(respond)
    manager = RunManager(
        tmp_path / "profile/.runs",
        WORKFLOWS,
        lambda: provider,
        external_tools_factory=build,
        workflow_registry=WorkflowRegistry(builtin_root=WORKFLOWS, installed_root=tmp_path / "installed"),
    )
    sessions = SessionStore(tmp_path / "profile/.sessions")
    tasks = manager.project_tasks = ProjectTasks(manager, sessions)
    project = tmp_path / "project"
    project.mkdir()
    pid = sessions.create_project("Resume")["id"]
    tasks.bind(pid, str(project))
    sid = sessions.create("Plan", pid, "Resume", workflow_id=FLOW)["id"]
    user = sessions.add_message(sid, "user", "Deliver the result")
    run = _start(
        tasks,
        pid,
        {
            "title": "Resume",
            "requirements": "Deliver the result",
            "acceptance": "read it",
            "requestId": "balance-demo",
            "baseRunId": None,
            "baseMode": "working-directory",
            "workflowId": FLOW,
            "source": {"sessionId": sid, "messageId": user["id"], "attachmentIds": []},
        },
    )
    key = run["id"]
    rd = Path(run["run_dir"])
    state = _finish(manager, key, tasks, pid)
    outcome = "balance_required" if outage == "balance" else "network_interrupted"
    field = outage + "Checkpoint"

    def restore(stamp):
        from forchat.run_continuation import resume_parameters

        return manager.resume(key, **resume_parameters({"expectedState": outcome, field: stamp}))

    assert state["status"] == "failed" and state.get("outcome") == outcome, state
    stamp = state[field]
    assert manager.graph(key, timeline=True)[field] == stamp
    original = tasks._state(tasks._directory(pid))
    assert not original.get("active_run_id")
    assert not (rd / "project-version.json").exists()
    with pytest.raises(ValueError, match="已结束"):
        manager.resume(key)
    if outage == "balance":
        with pytest.raises(RuntimeError, match="余额"):
            restore(stamp)
        paid = True
    with pytest.raises(ValueError, match="变化|匹配|中断"):
        restore(stamp + 1)
    note = project / "changed.txt"
    note.write_text("user edited", encoding="utf8")
    with pytest.raises(ValueError, match="变化"):
        restore(stamp)
    assert note.read_text(encoding="utf8") == "user edited"
    note.unlink()
    assert tasks._state(tasks._directory(pid)) == original
    assert restore(stamp)
    state = _finish(manager, key, tasks, pid)
    events = list(EventLog.iter_existing(rd))
    assert state["status"] == "done", state
    notices = [e for e in events if e["type"] == "worker_message" and e.get("text") == late_notice]
    assert [(e["worker_id"], e["delivery"]) for e in notices] == [("n001-root", 1)]
    assert tasks.binding(pid)["accepted_run_id"] == key
    assert (rd / "project-version.json").is_file()
    assert (rd / "workspace/result.txt").read_text(encoding="utf8") == "ok"
    assert len([e for e in events if e["type"] == "task_claimed"]) == 1
    assert [(e["worker_id"], e["delivery"]) for e in events if e["type"] == "worker_resumed"] == [
        ("n001-root", 1),
        ("n002-work", 1),
    ]
    assert [e["worker_id"] for e in events if e["type"] == "worker_created"] == list(scripts)
    assert [e["status"] for e in events if e["type"] == "run_finished"] == ["failed", "done"]
    assert not any(scripts.values())
    assert field not in manager.graph(key, timeline=True)
    with pytest.raises(ValueError):
        restore(stamp)


def test_only_explicit_model_service_checkpoints_can_reopen_a_finished_project():
    from forchat.primitives.worker_events import project_worker_events
    from forchat.run_continuation import resume_parameters
    from forchat.run_history import root_delivery_outcome

    approved = {"expectedState": "balance_required", "balanceCheckpoint": 35.4}
    assert resume_parameters(approved) == {"balance_checkpoint": 35.4}
    for invalid in (
        {"balanceCheckpoint": 1},
        {**approved, "text": "Replace original task"},
        {**approved, "balanceCheckpoint": None},
        {**approved, "balanceCheckpoint": True},
    ):
        with pytest.raises(ValueError):
            resume_parameters(invalid)
    events = [
        dict(type="worker_created", worker_id="owner", template="work", parent=None, ts=1),
        dict(type="worker_started", worker_id="owner", delivery=1, ts=2),
        dict(
            type="worker_error",
            worker_id="owner",
            delivery=1,
            ts=3,
            error="ModelStreamError: APIStatusError: Error code: 402 - Insufficient Balance",
        ),
        dict(
            type="worker_done",
            worker_id="owner",
            delivery=1,
            status="failed",
            reported=False,
            reason="stream_failed",
            ts=4,
        ),
        dict(type="run_finished", status="failed", ts=5),
    ]
    assert root_delivery_outcome(project_worker_events(events)).get("balanceCheckpoint") == 5
    events[2]["error"] = "ModelStreamError: APIStatusError: Error code: 402"
    assert root_delivery_outcome(project_worker_events(events)).get("balanceCheckpoint") == 5
    events[2]["error"] = "ModelStreamError: APIStatusError: Error code: 4021"
    assert "balanceCheckpoint" not in root_delivery_outcome(project_worker_events(events))
    events[2]["error"] = "project displayed Error code: 402 - Insufficient Balance"
    assert "balanceCheckpoint" not in root_delivery_outcome(project_worker_events(events))
    events[2]["error"] = "ModelStreamError: Error code: 402 - Insufficient Balance"
    events[3]["reported"] = True
    assert "balanceCheckpoint" not in root_delivery_outcome(project_worker_events(events))
    events[3]["reported"] = False
    events += [dict(type="run_resumed", ts=6), dict(type="run_finished", ts=7, status="failed")]
    assert "balanceCheckpoint" not in root_delivery_outcome(project_worker_events(events))
