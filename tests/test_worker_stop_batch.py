"""Cancellation between tool calls preserves history without executing the remainder."""
from threading import Event, Thread
from time import time

import pytest

from forchat.primitives import Runtime, WorkflowDef
from forchat.primitives.runtime_compact import sanitize_tool_messages
from forchat.providers import FakeProvider, tool_chunks
from forchat.worker_limiter import WorkerLimiter


@pytest.mark.parametrize(("reason", "status"), [("stopped", "killed"), ("budget_hard", "failed")])
def test_stop_is_rechecked_between_tool_calls(tmp_path, monkeypatch, reason, status):
    workflow = WorkflowDef.from_dict({
        "name": "interrupt-batch", "entry": "root", "limits": {"max_total_hard_tokens": 1000},
        "workers": {"root": {"role": "Work and report.", "tools": ["read_state", "write_fact", "report"]}},
    }, base_dir=tmp_path)
    provider = FakeProvider([tool_chunks([
        ("read_state", {}),
        ("write_fact", {"name": "after-stop", "content": "should not be written"}),
        ("report", {"verdict": "PASS", "summary": "should not be accepted"}),
    ])])
    runtime = Runtime(workflow, provider, tmp_path / "run")
    execute_tool = runtime._execute_tool

    def stop_after_read(worker, template, call, messages):
        result = execute_tool(worker, template, call, messages)
        if call["name"] == "read_state":
            if reason == "stopped":
                assert runtime.force_stop(worker.id)
            else:
                runtime._charge_total(1000)
        return result

    monkeypatch.setattr(runtime, "_execute_tool", stop_after_read)
    try:
        root = runtime.start("Check what was already saved.")
        assert "after-stop" not in runtime.load_facts(root.id)
        assert root.status == status
        done, = runtime.log.query(type="worker_done", worker_id=root.id)
        assert done["reason"] == reason
        assert [event["tool"] for event in runtime.log.query(type="tool_call")] == ["read_state"]
        skipped = runtime.log.query(type="tool_rejected", worker_id=root.id)
        assert [(event["tool"], event["reason"]) for event in skipped] == [("write_fact", reason), ("report", reason)]

        snapshot = runtime.load_worker_state(root.id)
        assert not snapshot["reported"]
        transcript = snapshot["messages"]
        assert sanitize_tool_messages(transcript) == 0
        results = [message for message in transcript if message["role"] == "tool"]
        assert len(results) == 3
        assert results[1]["tool_call_id"] == skipped[0]["tool_call_id"]
        assert results[2]["tool_call_id"] == skipped[1]["tool_call_id"]
        assert all("工具未执行" in message["content"] for message in results[1:])
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()


def _shutdown_workflow(tmp_path):
    return WorkflowDef.from_dict({
        "name": "cancel-run", "entry": "root", "limits": {"max_concurrent": 1},
        "workers": {
            "root": {"role": "Coordinate and report.", "tools": ["report"], "can_spawn": ["leaf"],
                     "hooks": {"on_fail": [{"spawn": "leaf", "task": "recover"}]}},
            "leaf": {"role": "Finish and report.", "tools": ["report"]},
        },
    }, base_dir=tmp_path)


def test_run_stop_skips_queued_remote_worker_and_failure_spawn(tmp_path):
    started = Event()
    release = Event()
    remote_calls = []

    def remote(payload, cancel):
        remote_calls.append(payload["worker"]["task"])
        started.set()
        assert release.wait(3)
        return {"status": "killed" if cancel() else "done"}

    runtime = Runtime(_shutdown_workflow(tmp_path), FakeProvider([]), tmp_path / "run", remote_executor=remote)
    root = runtime._create_worker("root", "coordinate", None, 0)
    root.status = "running"
    runtime._run_active = True
    first = runtime._create_worker("leaf", "active", root, 1)
    queued = runtime._create_worker("leaf", "queued", root, 1)
    try:
        runtime._submit(first)
        assert started.wait(3)
        runtime._submit(queued)
        affected = runtime.stop_all()
        runtime._finish(root, "stopped", reported=False)
        release.set()
        runtime.scheduler.shutdown()
        assert remote_calls == ["active"]
        assert affected == 3
        assert queued.status == "killed" and runtime._futures[queued.id].done()
        assert not runtime.log.query(type="hook_spawn")
        done, = runtime.log.query(type="worker_done", worker_id=queued.id)
        assert done["reason"] == "stopped"
    finally:
        release.set()
        runtime.scheduler.shutdown()
        runtime.log.close()


def test_run_stop_releases_dispatch_waiting_for_global_slot(tmp_path, monkeypatch):
    limiter = WorkerLimiter(1)
    assert limiter.acquire()
    waiting, returned = Event(), Event()
    acquire = limiter.acquire

    def watch_acquire(timeout=None):
        waiting.set()
        return acquire(timeout=timeout)

    monkeypatch.setattr(limiter, "acquire", watch_acquire)
    runtime = Runtime(_shutdown_workflow(tmp_path), FakeProvider([]), tmp_path / "run", worker_limiter=limiter)
    root = runtime._create_worker("root", "coordinate", None, 0)
    queued = runtime._create_worker("leaf", "queued", root, 1)

    def submit():
        runtime._submit(queued)
        returned.set()

    thread = Thread(target=submit, daemon=True)
    thread.start()
    try:
        assert waiting.wait(2)
        runtime.stop_all()
        assert returned.wait(1)
        assert limiter.active == 1  # The occupied slot belongs to another execution.
        assert queued.status == "killed" and runtime._futures[queued.id].done()
        assert not runtime.log.query(type="worker_started", worker_id=queued.id)
    finally:
        limiter.release()
        thread.join(3)
        runtime.scheduler.shutdown()
        runtime.log.close()


@pytest.mark.parametrize(("interrupt", "reason", "status"), [
    ("stop_all", "stopped", "killed"),
    ("stop_worker", "stopped", "killed"),
    ("deadline", "wall_clock", "failed"),
])
@pytest.mark.parametrize("during_setup", [False, True])
def test_interruption_during_launch_prevents_remote_dispatch(tmp_path, monkeypatch, interrupt, reason, status,
                                                            during_setup):
    def unexpected_remote(*args):
        pytest.fail("cancelled worker must not be sent to the remote executor")

    runtime = Runtime(_shutdown_workflow(tmp_path), FakeProvider([]), tmp_path / "run",
                      remote_executor=unexpected_remote)
    root = runtime._create_worker("root", "coordinate", None, 0)
    leaf = runtime._create_worker("leaf", "prepare", root, 1)

    def stop_launch():
        if interrupt == "stop_all":
            runtime.stop_all()
        elif interrupt == "stop_worker":
            runtime._tool_stop_worker(root, runtime.wf.workers[root.template], {"worker_id": leaf.id})
        else:
            runtime.run_deadline = time() - 1

    def prepare(worker):
        assert during_setup and worker is leaf
        stop_launch()

    monkeypatch.setattr(runtime, "_bind_worker_workspace", prepare)
    try:
        if not during_setup:
            stop_launch()
        runtime._run_child_worker(leaf)
        assert leaf.status == status
        done, = runtime.log.query(type="worker_done", worker_id=leaf.id)
        assert done["reason"] == reason
        assert not runtime.log.query(type="worker_started", worker_id=leaf.id)
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()
