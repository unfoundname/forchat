"""Run queue scheduling self-check."""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from unittest.mock import DEFAULT, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat.primitives import EventLog
from forchat.providers import FakeProvider, tool_chunks
from forchat.run_scheduler import RunScheduler, RunTicket
from forchat.server import RunManager

ROOT = Path(__file__).resolve().parents[1]


def _ticket(name: str, workflow: str = "minimal") -> RunTicket:
    return RunTicket(id=name, workflow=workflow, runtime=None, goal="")


def test_limits_and_finish() -> None:
    scheduler = RunScheduler(max_active=2, max_per_workflow=1)
    scheduler.add(_ticket("a"))
    scheduler.add(_ticket("b"))
    ready = scheduler.take_ready()
    assert [ticket.id for ticket in ready] == ["a"]
    scheduler.finish(ready[0])
    assert [ticket.id for ticket in scheduler.take_ready()] == ["b"]


def test_pause_and_cancel() -> None:
    scheduler = RunScheduler(max_active=1, max_per_workflow=1)
    scheduler.add(_ticket("a"))
    scheduler.add(_ticket("b"))
    assert scheduler.pause("a") is True
    ready = scheduler.take_ready()
    assert [ticket.id for ticket in ready] == ["b"]
    scheduler.finish(ready[0])
    assert scheduler.resume("a") is True
    assert [ticket.id for ticket in scheduler.take_ready()] == ["a"]
    assert scheduler.cancel("b") is None


def test_equal_priority_uses_enqueue_order_even_after_pause() -> None:
    scheduler = RunScheduler(max_active=1, max_per_workflow=1)
    second = _ticket("a-second")
    first = _ticket("z-first")
    scheduler.add(first)
    scheduler.add(second)
    reserved, = scheduler.take_ready()
    assert reserved.id == first.id
    scheduler.defer(reserved)
    assert scheduler.resume(first.id)
    resumed, = scheduler.take_ready()
    assert resumed.id == first.id


def _wait_state(manager, run_id: str, state: str, timeout: float = 2.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        current = manager.status(run_id)
        if current and current.get("status") == state:
            return
        time.sleep(0.02)
    raise AssertionError(f"{run_id} did not reach {state}: {manager.status(run_id)}")


def test_manager_runs_second_after_slot_frees() -> None:
    gate = threading.Event()

    def slow_provider() -> FakeProvider:
        def responder(messages):
            gate.wait(timeout=3)
            return tool_chunks([("report", {"verdict": "PASS", "summary": "slow"})])

        return FakeProvider(responder)

    manager = RunManager(
        runs_root=tmpdir() / ".runs",
        workflows_root=ROOT / "examples" / "workflows",
        provider_factory=slow_provider,
        max_active_runs=1,
        max_runs_per_workflow=1,
    )
    first = manager.start("minimal", "first")
    second = manager.start("minimal", "second")
    assert second["status"] == "queued", (first, second, manager.queue_snapshot())
    _wait_state(manager, first["id"], "running")
    assert manager.pause(first["id"]) is True
    _wait_state(manager, first["id"], "paused")
    assert manager.resume(first["id"]) is True
    assert manager.pause(second["id"]) is True
    _wait_state(manager, second["id"], "paused")
    assert manager.resume(second["id"]) is True
    gate.set()
    deadline = time.time() + 5
    while time.time() < deadline:
        if manager.status(first["id"])["status"] == "done" and manager.status(second["id"])["status"] == "done":
            events = EventLog(Path(first["run_dir"])).read()
            assert any(event.get("type") == "workspace_created" for event in events)
            assert any(event.get("type") == "workspace_worker" for event in events)
            assert (Path(first["run_dir"]) / "workspace").is_dir()
            return
        time.sleep(0.05)
    raise AssertionError("queued run did not start after slot freed")


def test_defaults_allow_hundred_global_and_per_workflow() -> None:
    manager = RunManager(
        runs_root=tmpdir() / ".runs",
        workflows_root=ROOT / "examples" / "workflows",
        provider_factory=lambda: FakeProvider(lambda messages: []),
    )
    snapshot = manager.queue_snapshot()
    assert snapshot["max_active"] == 100
    assert snapshot["max_per_workflow"] == 100


class HoldingPool:
    def __init__(self):
        self.tasks = []

    def submit(self, task):
        self.tasks.append(task)


def test_pause_before_pool_entry_defers_run_and_invalidates_old_callback() -> None:
    pool = HoldingPool()
    provider = FakeProvider([tool_chunks([("report", {"verdict": "PASS", "summary": "ready"})])])
    manager = RunManager(tmpdir() / ".runs", ROOT / "examples" / "workflows", lambda: provider,
                         thread_pool=pool, max_active_runs=1)
    queued = manager.start("minimal", "Start only after resuming")
    run_id = queued["id"]
    assert queued["status"] == "queued"
    assert manager.queue_snapshot()["active_runs"] == []
    assert manager.queue_snapshot()["queued_runs"] == [{"id": run_id, "workflow": "minimal", "paused": False}]
    assert manager.pause(run_id) is True
    assert manager.status(run_id)["status"] == "paused"
    assert manager.resume(run_id) is True
    before_pause, after_resume = pool.tasks
    before_pause()
    assert provider.calls == 0
    assert manager.status(run_id)["status"] == "queued"
    after_resume()
    assert provider.calls == 1
    assert manager.status(run_id)["status"] == "done"


def test_cancel_before_pool_entry_frees_reservation_without_starting_cancelled_run() -> None:
    pool = HoldingPool()
    provider = FakeProvider([tool_chunks([("report", {"verdict": "PASS", "summary": "ready"})])])
    manager = RunManager(tmpdir() / ".runs", ROOT / "examples" / "workflows", lambda: provider,
                         thread_pool=pool, max_active_runs=1)
    first = manager.start("minimal", "Cancel before opening")
    second = manager.start("minimal", "Run after cancellation")
    runtime = manager._runtimes[first["id"]]
    with patch.object(runtime, "release_secrets") as release:
        assert manager.stop(first["id"]) == 1
        release.assert_called_once_with()
    assert runtime.log._closed
    assert manager.status(first["id"])["status"] == "cancelled"
    cancelled, next_job = pool.tasks
    cancelled()
    assert provider.calls == 0
    assert not any(event["type"] == "worker_started" for event in EventLog.iter_existing(Path(first["run_dir"])))
    restarted = RunManager(manager.runs_root, manager.workflows_root, lambda: provider, thread_pool=pool)
    outcome = restarted.status(first["id"])
    assert outcome is not None and outcome["status"] == "cancelled" and outcome["finished"]
    assert [entry["id"] for entry in restarted.list_runs()] == [first["id"]]
    next_job()
    assert provider.calls == 1
    assert manager.status(second["id"])["status"] == "done"

    assert manager.resume(second["id"]) is True
    assert manager.stop(second["id"]) == 1
    pool.tasks[-1]()
    assert provider.calls == 1
    result = restarted.status(second["id"])
    assert result is not None and result["status"] == "done"
    assert result["last_report"]["verdict"] == "PASS"


def test_cleanup_failure_releases_slot_and_runs_remaining_steps() -> None:
    pool = HoldingPool()
    provider = FakeProvider([tool_chunks([("report", {"verdict": "PASS", "summary": "ready"})])] * 2)
    manager = RunManager(tmpdir() / ".runs", ROOT / "examples" / "workflows", lambda: provider,
                         thread_pool=pool, max_active_runs=1)
    first = manager.start("minimal", "Run with cleanup faults")
    second = manager.start("minimal", "Start after failed cleanup")
    runtime = manager._runtimes[first["id"]]
    runtime.memory_job = object()
    completed = []
    manager._scheduler.active[first["id"]].on_finished = completed.append

    with patch.object(runtime, "release_secrets", side_effect=OSError("secret cleanup fault")), patch.object(
        runtime, "release_execution_reservation", side_effect=OSError("reservation cleanup fault"),
    ), patch("forchat.run_queue.close_memory_job", side_effect=OSError("memory cleanup fault")) as close_job, patch(
        "forchat.run_queue.logger", create=True,
    ) as logger:
        pool.tasks[0]()
        close_job.assert_called_once_with(runtime.memory_job)
        assert logger.exception.call_count == 3
    assert runtime.log._closed
    assert completed == [Path(first["run_dir"])]
    assert (Path(first["run_dir"]) / "report.md").is_file()
    assert first["id"] not in manager._runtimes and first["id"] not in manager._running
    pool.tasks[1]()
    assert manager.status(first["id"])["status"] == "done"
    assert manager.status(second["id"])["status"] == "done"
    assert manager.queue_snapshot()["queued"] == manager.queue_snapshot()["active"] == 0


def test_failed_pool_submission_closes_unstarted_journal() -> None:
    pool = HoldingPool()
    provider = FakeProvider([])
    manager = RunManager(tmpdir() / ".runs", ROOT / "examples" / "workflows", lambda: provider,
                         thread_pool=pool, max_active_runs=1)
    runtime = []
    close = manager._close_runtime_job

    def collect(run):
        runtime.append(run)
        close(run)

    with patch.object(pool, "submit", side_effect=RuntimeError("pool unavailable")), patch.object(
        manager, "_close_runtime_job", side_effect=collect,
    ):
        result = manager.start("minimal", "Never starts")
    assert result["status"] == "cancelled"
    assert len(runtime) == 1 and runtime[0].log._closed
    assert manager.queue_snapshot()["queued"] == manager.queue_snapshot()["active"] == 0
    assert result["id"] not in manager._runtimes and provider.calls == 0


def test_rejected_pool_submission_immediately_dispatches_next_waiting_run() -> None:
    pool = HoldingPool()
    provider = FakeProvider([tool_chunks([("report", {"verdict": "PASS", "summary": "ready"})])] * 2)
    manager = RunManager(tmpdir() / ".runs", ROOT / "examples" / "workflows", lambda: provider,
                         thread_pool=pool, max_active_runs=1)
    first = manager.start("minimal", "Hold the only slot")
    rejected = manager.start("minimal", "Refuse this submission")
    last = manager.start("minimal", "Launch after the refusal")
    assert len(pool.tasks) == 1

    with patch.object(pool, "submit", wraps=pool.submit,
                      side_effect=[RuntimeError("one submission refused"), DEFAULT]) as submit:
        pool.tasks[0]()
        assert submit.call_count == 2

    assert manager.status(first["id"])["status"] == "done"
    assert manager.status(rejected["id"])["status"] == "cancelled"
    assert manager.status(last["id"])["status"] == "queued"
    restarted = RunManager(manager.runs_root, manager.workflows_root, lambda: provider, thread_pool=pool)
    recovered = restarted.status(rejected["id"])
    assert recovered is not None and recovered["status"] == "cancelled" and recovered["finished"]
    events = list(EventLog.iter_existing(Path(rejected["run_dir"])))
    finish, = (event for event in events if event["type"] == "run_finished")
    assert finish["reason"] == "pool_submission_failed"
    assert not any(event["type"] == "worker_started" for event in events)
    assert provider.calls == 1
    pool.tasks[1]()
    assert provider.calls == 2
    assert manager.status(last["id"])["status"] == "done"
    assert manager.queue_snapshot()["queued"] == manager.queue_snapshot()["active"] == 0


def main() -> int:
    return run("Run 队列自检", [
        ("并发/单 workflow 限制", test_limits_and_finish),
        ("暂停/恢复/取消", test_pause_and_cancel),
        ("同优先级按入队先后", test_equal_priority_uses_enqueue_order_even_after_pause),
        ("运行槽释放后启动排队任务", test_manager_runs_second_after_slot_frees),
        ("默认并发 100/100", test_defaults_allow_hundred_global_and_per_workflow),
        ("入线程池前暂停和恢复", test_pause_before_pool_entry_defers_run_and_invalidates_old_callback),
        ("入线程池前取消", test_cancel_before_pool_entry_frees_reservation_without_starting_cancelled_run),
        ("清理失败仍释放队列槽", test_cleanup_failure_releases_slot_and_runs_remaining_steps),
        ("线程池提交失败关闭日志", test_failed_pool_submission_closes_unstarted_journal),
        ("线程池拒绝后继续派发下一项", test_rejected_pool_submission_immediately_dispatches_next_waiting_run),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
