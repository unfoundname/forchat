"""An executor crash after dispatch retains original Worker launch inputs."""
from __future__ import annotations

import json
import os
import sys
from concurrent.futures import Future
from hashlib import sha256
from pathlib import Path

import pytest

from forchat import __main__ as cli
from forchat import exec as exec_mod
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.scheduler import Scheduler
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build
from forchat.workflows import runtime_lifecycle

ROOT = Path(__file__).resolve().parents[1]
FORK_MESSAGE = "This exact conversation arrived in the spawn response."
REVIEWER = "n002-reviewer"
PASS = tool_chunks([("report", {"verdict": "PASS", "summary": "Finished"})])
FAIL = tool_chunks([("report", {"verdict": "FAIL", "summary": "Review unavailable"})])


class InlineScheduler(Scheduler):
    def submit(self, fn, *args, **kwargs):
        # Force recovered work to finish as early as the coordinator allows it.
        future = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except Exception as exc:
            future.set_exception(exc)
        return future


def _runtime(directory, provider):
    workspace = RunWorkspace.at(directory / "workspace")
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "cold-dispatch", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "coordinate", "can_spawn": ["reviewer"], "required_review": "reviewer",
                     "tools": ["read_state", "spawn", "wait_workers", "report"]},
            "reviewer": {"role": "independent review", "tools": ["read_state", "report"],
                         "hooks": {"on_start": [{"action": "notify"}]}},
        },
    }, directory, known_tools=set(tools))
    return Runtime(workflow, provider, directory, workspace=workspace, guard=Policy(workspace.root).check,
                   external_tools=tools)


def _crash(directory, point):
    candidate = b"approved original"
    review = tool_chunks([("spawn", {
        "template": "reviewer", "task": "Verify the assigned input.",
        "wait": point == "started-stopped", "fork_context": True,
        "paths": ["candidate.txt"],
        "required_inputs": [{"path": "candidate.txt", "sha256": sha256(candidate).hexdigest()}],
    })])
    review[0]["choices"][0]["delta"]["content"] = FORK_MESSAGE
    turns = iter([tool_chunks([("read_state", {})]), review, tool_chunks([("read_state", {})])])

    def provider(messages):
        if point == "started-stopped" and "模板 reviewer，" in messages[0]["content"]:
            if runtime.load_worker_state(REVIEWER) is not None:
                assert runtime.force_stop(REVIEWER)
                os._exit(74)
        return next(turns)

    runtime = _runtime(directory, FakeProvider(provider))
    (runtime.workspace.root / "candidate.txt").write_bytes(candidate)

    def kill(*args, **kwargs):
        os._exit(74)

    if point == "admitted":
        bind = runtime._bind_worker_workspace

        def crash_before_child_workspace(worker):
            if worker.parent_id is not None:
                kill()
            return bind(worker)

        runtime._bind_worker_workspace = crash_before_child_workspace
    elif point == "created":
        runtime._submit = kill
    elif point == "force-stopped":
        def stop_before_queue(worker):
            assert runtime.force_stop(worker.id)
            kill()

        runtime._submit = stop_before_queue
    elif point != "started-stopped":
        runtime.scheduler.submit = kill
    runtime.start("Deliver the original assignment")


def _stop_coordinator(tmp_path, point):
    async_log = "1" if point in ("force-stopped", "started-stopped") else "0"
    proc = exec_mod.spawn([sys.executable, str(Path(__file__).resolve()), str(tmp_path), point], cwd=ROOT,
                          env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path), "FORCHAT_EVENT_ASYNC": async_log})
    stdout, stderr = proc.communicate(timeout=15)
    assert proc.returncode == 74, (proc.returncode, stdout, stderr)

    if point == "corrupt-context":
        (tmp_path / "workers" / f"{REVIEWER}.launch.json").write_bytes(b"[]")
    if point == "changed-pin":
        (tmp_path / "workspace" / "candidate.txt").write_bytes(b"changed original")


@pytest.mark.parametrize("point", ["created", "queued", "admitted", "corrupt-context", "changed-pin",
                                   "force-stopped", "started-stopped"])
def test_resume_requeues_only_unchanged_unstarted_child(tmp_path, monkeypatch, point):
    _stop_coordinator(tmp_path, point)
    child_messages = []
    root_turns = iter([tool_chunks([("wait_workers", {"worker_ids": [REVIEWER]})]), PASS, FAIL])

    def respond(messages):
        if "模板 reviewer，" in messages[0]["content"]:
            child_messages.extend(messages)
            return PASS
        return next(root_turns)

    runtime = _runtime(tmp_path, FakeProvider(respond))
    monkeypatch.setattr(runtime_lifecycle, "Scheduler", InlineScheduler)
    try:
        child = runtime.workers[REVIEWER]
        stopped = point in ("force-stopped", "started-stopped")
        assert child.status == ("killed" if stopped else "interrupted")
        assert bool(runtime.load_worker_state(REVIEWER)) == (point == "started-stopped")
        assert child.scope == ["candidate.txt"]
        root = runtime.auto_resume("Continue the original assignment")
        admitted = runtime.log.query(type="worker_launch_started", worker_id=REVIEWER)
        started = runtime.log.query(type="worker_started", worker_id=REVIEWER)
        assert len(runtime.log.query(type="worker_created", worker_id=REVIEWER)) == 1
        if point in ("created", "queued"):
            assert root.status == "done" and root.report.verdict == "PASS"
            assert child.status == "done" and child.delivery == 1
            assert len(admitted) == len(started) == 1
            assert any(message.get("content") == FORK_MESSAGE for message in child_messages)
            assert len(runtime.log.query(type="hook_action", worker_id=REVIEWER)) == 1
        elif point == "changed-pin":
            assert root.report.verdict == "FAIL"
            assert child.status == "failed" and not started and not child_messages
            assert runtime.log.query(type="worker_done", worker_id=REVIEWER)[0]["reason"] == "input_handoff_invalidated"
        elif stopped:
            assert root.report.verdict == "FAIL" and child.status == "killed" and not child_messages
            assert len(admitted) == len(started) == int(point == "started-stopped")
            assert runtime.log.query(type="worker_force_stopped", worker_id=REVIEWER)
        else:
            assert root.report.verdict == "FAIL"
            assert child.status == "interrupted" and not started and not child_messages
            assert len(admitted) == int(point == "admitted")
        assert not runtime.log.query(type="hook_action", worker_id=REVIEWER) or point in (
            "created", "queued", "started-stopped",
        )
    finally:
        runtime.log.close()


@pytest.mark.parametrize("point", ["queued", "changed-pin", "corrupt-context", "admitted", "force-stopped"])
def test_resume_single_unstarted_child_after_coordinator_exit(tmp_path, monkeypatch, point):
    _stop_coordinator(tmp_path, point)
    child_messages = []
    root_turns = iter([PASS, FAIL])

    def respond(messages):
        if "模板 reviewer，" in messages[0]["content"]:
            child_messages.extend(messages)
            return PASS
        return next(root_turns)

    runtime = _runtime(tmp_path, FakeProvider(respond))
    stale = _runtime(tmp_path, FakeProvider([])) if point == "queued" else None
    (tmp_path / "workflow.json").write_text(json.dumps(runtime.wf.to_dict()), encoding="utf-8")
    monkeypatch.setattr(cli, "_assemble", lambda _workflow, _directory: runtime)
    monkeypatch.setattr(cli, "connect_from_config", lambda: None)
    monkeypatch.setattr(cli, "close_all", lambda: None)
    try:
        reviewer = runtime.workers[REVIEWER]
        assert runtime.load_worker_state(REVIEWER) is None and reviewer.scope == ["candidate.txt"]
        code = cli._resume_worker(tmp_path, REVIEWER)
        reviewer = runtime.workers[REVIEWER]
        assert len(runtime.log.query(type="worker_created", worker_id=REVIEWER)) == 1
        assert reviewer.delivery == 1
        admitted = runtime.log.query(type="worker_launch_started", worker_id=REVIEWER)
        started = runtime.log.query(type="worker_started", worker_id=REVIEWER)
        if point == "queued":
            assert code == 0 and reviewer.status == "done"
            assert len(admitted) == len(started) == 1
            assert any(message.get("content") == FORK_MESSAGE for message in child_messages)
            assert len(runtime.log.query(type="hook_action", worker_id=REVIEWER)) == 1
            with pytest.raises(KeyError):
                stale.resume_worker(REVIEWER)  # It was built before the first resume completed.

            root = runtime.auto_resume("Review this phase before delivery")
            assert root.report.verdict == "FAIL"
            rejection, = runtime.log.query(type="report_rejected", worker_id=root.id)
            assert rejection["reason"] == "required_review" and "早于本轮" in rejection["error"]
        elif point == "changed-pin":
            assert code == 1 and reviewer.status == "failed" and len(admitted) == 1
            assert not started and not child_messages
            done, = runtime.log.query(type="worker_done", worker_id=REVIEWER)
            assert done["reason"] == "input_handoff_invalidated"
        else:
            assert code == 2 and not started and not child_messages
            assert len(admitted) == int(point == "admitted")
            if point == "force-stopped":
                assert reviewer.status == "killed"
    finally:
        if stale is not None:
            stale.scheduler.shutdown()
            stale.log.close()
        runtime.log.close()


@pytest.mark.parametrize("restore_retry", [False, True])
def test_whole_run_resume_refreshes_a_stale_cold_child_claim(tmp_path, monkeypatch, restore_retry):
    _stop_coordinator(tmp_path, "queued")
    standalone = _runtime(tmp_path, FakeProvider([PASS]))
    root_inputs = []
    root_turns = iter([tool_chunks([("wait_workers", {"worker_ids": [REVIEWER]})]), PASS, FAIL])

    def respond(messages):
        if "模板 reviewer，" in messages[0]["content"]:
            return PASS
        root_inputs.append([dict(message) for message in messages])
        return next(root_turns)

    stale = _runtime(tmp_path, FakeProvider(respond))
    try:
        assert REVIEWER in stale._unstarted_workers
        reviewer = standalone.resume_worker(REVIEWER)
        assert reviewer.status == "done" and reviewer.budget.spent_tokens > 0
        root = stale.workers["n001-root"]
        stale._queue_input(root, "Retain the already accepted continuation", kind="resume")
        monkeypatch.setattr(runtime_lifecycle, "Scheduler", InlineScheduler)
        if restore_retry:
            load = stale.load_worker_state

            def unavailable(worker_id):
                if worker_id == REVIEWER:
                    raise OSError("snapshot temporarily unavailable")
                return load(worker_id)

            with monkeypatch.context() as fault:
                fault.setattr(stale, "load_worker_state", unavailable)
                with pytest.raises(OSError, match="temporarily unavailable"):
                    stale.auto_resume()

        root = stale.auto_resume()

        assert root.report.verdict == "FAIL"
        assert stale.workers[REVIEWER].report.summary == reviewer.report.summary
        assert stale.workers[REVIEWER].budget.spent_tokens == reviewer.budget.spent_tokens
        assert [event["delivery"] for event in stale.log.query(type="worker_started", worker_id=REVIEWER)] == [1]
        assert len(stale.log.query(type="worker_launch_started", worker_id=REVIEWER)) == 1
        assert len(stale.log.query(type="hook_action", worker_id=REVIEWER)) == 1
        assert sum(message["role"] == "user" and "Retain the already accepted" in str(message.get("content"))
                   for message in root_inputs[0]) == 1
        rejected, = stale.log.query(type="report_rejected", worker_id=root.id)
        assert rejected["reason"] == "required_review" and "早于本轮" in rejected["error"]
    finally:
        standalone.log.close()
        stale.log.close()


def test_standalone_resume_rejects_an_already_advanced_delivery(tmp_path):
    spawn = tool_chunks([("spawn", {"template": "reviewer", "task": "Review this candidate", "wait": True})])
    initial = _runtime(tmp_path, FakeProvider([spawn, PASS, PASS]))
    try:
        assert initial.start("Complete initial delivery").status == "done"
        assert initial.workers[REVIEWER].delivery == 1
    finally:
        initial.log.close()

    first = _runtime(tmp_path, FakeProvider([PASS]))
    stale_provider = FakeProvider([PASS])
    stale = _runtime(tmp_path, stale_provider)
    try:
        assert first.resume_worker(REVIEWER).delivery == 2
        with pytest.raises(KeyError, match="状态已变化"):
            stale.resume_worker(REVIEWER)
        assert stale_provider.calls == 0
        assert [event["delivery"] for event in stale.log.query(type="worker_started", worker_id=REVIEWER)] == [1, 2]
    finally:
        first.log.close()
        stale.scheduler.shutdown()
        stale.log.close()

    current = _runtime(tmp_path, FakeProvider([PASS]))
    try:
        assert current.resume_worker(REVIEWER).delivery == 3
        assert [event["delivery"] for event in current.log.query(type="worker_started", worker_id=REVIEWER)] == [1, 2, 3]
    finally:
        current.log.close()


if __name__ == "__main__":
    _crash(Path(sys.argv[1]), sys.argv[2])
