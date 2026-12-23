from collections import Counter
from threading import Event, Lock
from time import monotonic, sleep

from forchat.primitives.scheduler import Scheduler
from forchat.worker_limiter import WorkerLimiter


def wait_for_registered_runs(limiter, count):
    # Release the held slot only after the other runs have registered their demand.
    deadline = monotonic() + 5
    while monotonic() < deadline:
        with limiter._lock:
            if len(limiter._waiters) == count:
                return
        sleep(0.001)
    raise AssertionError(f"expected {count} registered runs")


def test_backlogged_run_hands_first_slots_to_waiting_runs():
    limiter = WorkerLimiter(1)
    a, b, c = [Scheduler(1, limiter) for _ in range(3)]
    started, release = Event(), Event()
    order = []
    guard = Lock()

    def work(project, *, hold=False):
        assert guard.acquire(blocking=False), "two workers entered the single slot"
        try:
            assert limiter.active == 1
            order.append(project)
            if hold:
                started.set()
                assert release.wait(10)
        finally:
            guard.release()

    try:
        futures = [a.submit(work, "A", hold=True)]
        assert started.wait(5)
        futures.extend(a.submit(work, "A") for _ in range(23))
        futures.append(b.submit(work, "B"))
        wait_for_registered_runs(limiter, 1)
        futures.append(c.submit(work, "C"))
        wait_for_registered_runs(limiter, 2)
        release.set()
        for future in futures:
            future.result(timeout=5)
        assert order[:3] == ["A", "B", "C"], order
        assert Counter(order) == {"A": 24, "B": 1, "C": 1}
    finally:
        release.set()
        for scheduler in (a, b, c):
            scheduler.shutdown()
    assert limiter.active == 0


def test_cancelling_a_waiting_run_passes_its_turn_to_the_next():
    limiter = WorkerLimiter(1)
    assert limiter.acquire()
    cancelled_run, ready_run = Scheduler(1, limiter), Scheduler(1, limiter)
    started = []
    try:
        cancelled = cancelled_run.submit(started.append, "cancelled")
        wait_for_registered_runs(limiter, 1)
        admitted = ready_run.submit(started.append, "ready")
        wait_for_registered_runs(limiter, 2)
        assert cancelled.cancel()
        assert limiter.active == 1
    finally:
        limiter.release()
        cancelled_run.shutdown()
        ready_run.shutdown()
    assert admitted.result(timeout=1) is None
    assert started == ["ready"]
    assert limiter.active == 0
