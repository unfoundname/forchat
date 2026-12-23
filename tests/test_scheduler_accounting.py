from threading import Event, Thread

import pytest

from forchat.primitives.scheduler import Scheduler
from forchat.worker_limiter import WorkerLimiter


def test_deeper_followup_cannot_overtake_an_older_ready_sibling():
    scheduler = Scheduler(max_concurrent=1)
    started, spawn = Event(), Event()
    order = []

    def lead():
        started.set()
        assert spawn.wait(5)
        nested = scheduler.submit(order.append, "nested")
        with scheduler.waiting(lambda: False):
            nested.result(timeout=5)

    try:
        parent = scheduler.submit(lead)
        assert started.wait(5)
        sibling = scheduler.submit(order.append, "sibling")
        spawn.set()
        parent.result(timeout=10)
        sibling.result(timeout=5)
        assert order == ["sibling", "nested"]
        assert scheduler.stats()["peak_running"] == 1
    finally:
        spawn.set()
        scheduler.shutdown()


def test_default_requirement_pool_can_start_the_observed_ready_burst_without_starving_the_queue(tmp_path):
    from threading import Barrier

    from test_requirement_plan import _workflow

    from forchat.primitives import Runtime
    from forchat.providers import FakeProvider

    shared = WorkerLimiter(16)
    runtime = Runtime(_workflow(), FakeProvider([]), tmp_path, worker_limiter=shared)
    barrier = Barrier(16, timeout=3)
    try:
        jobs = [runtime.scheduler.submit(barrier.wait) for _ in range(16)]
        assert {job.result(timeout=6) for job in jobs} == set(range(16))
        assert runtime.scheduler.stats()["peak_running"] == 16
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()
    assert shared.active == 0


def test_cancelling_queued_work_releases_each_pending_slot_once():
    scheduler = Scheduler(max_concurrent=1)
    entered, release = Event(), Event()
    executed = []

    def occupy_slot():
        entered.set()
        assert release.wait(10)

    try:
        active = scheduler.submit(occupy_slot)
        assert entered.wait(5)
        discarded = [scheduler.submit(executed.append, i) for i in range(3)]
        kept = scheduler.submit(executed.append, "kept")
        assert scheduler.stats()["pending"] == 4
        assert not active.cancel()
        for task in discarded:
            assert task.cancel()
            assert task.cancel()
        assert scheduler.stats() == {
            "max_concurrent": 1, "submitted": 5, "running": 1, "pending": 1, "peak_running": 1,
        }
        release.set()
        active.result(timeout=5)
        kept.result(timeout=5)
    finally:
        release.set()
        scheduler.shutdown()
    assert executed == ["kept"]
    assert scheduler.stats()["pending"] == scheduler.stats()["running"] == 0


@pytest.mark.parametrize("retry", [False, True])
def test_refused_admission_thread_discards_the_job_and_allows_reuse(monkeypatch, retry):
    limiter = WorkerLimiter(1)
    assert limiter.acquire(timeout=1)
    scheduler = Scheduler(max_concurrent=1, limiter=limiter)
    executed = []

    def fail_to_start(thread):
        assert thread.name == "worker-admission"
        raise RuntimeError("cannot start admission thread")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(Thread, "start", fail_to_start)
            with pytest.raises(RuntimeError, match="cannot start admission thread"):
                scheduler.submit(executed.append, "rejected")
        assert scheduler.stats()["pending"] == scheduler.stats()["submitted"] == 0
        if retry:
            accepted = scheduler.submit(executed.append, "new")
            assert scheduler.stats()["pending"] == 1
    finally:
        limiter.release()
        shutdown = Thread(target=scheduler.shutdown, daemon=True)
        shutdown.start()
        shutdown.join(5)
    assert not shutdown.is_alive(), "shutdown must not wait for a dispatcher that could not start"
    if retry:
        accepted.result(timeout=1)
    assert executed == (["new"] if retry else [])
    assert limiter.active == scheduler.stats()["pending"] == 0
