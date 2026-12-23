"""Callback failures must not consume executor capacity."""
import logging
from queue import Queue
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from forchat import warm_pool
from forchat.warm_pool import WarmThreadPool


def test_failed_callback_does_not_block_later_tasks_or_close(caplog):
    pool = WarmThreadPool(warm=0, max_workers=1)
    calls = []
    closed = Event()
    failure = OSError("archive unavailable")

    def fail():
        calls.append("first")
        raise failure

    def succeed():
        calls.append("second")

    def close():
        pool.close(wait=True)
        closed.set()

    pool.submit(fail)
    pool.submit(succeed)
    Thread(target=close, daemon=True).start()

    assert closed.wait(3)
    assert calls == ["first", "second"]
    record, = [record for record in caplog.records if record.name == "forchat.warm_pool"]
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None and record.exc_info[1] is failure


def test_pre_warming_respects_worker_limit():
    pool = WarmThreadPool(warm=4, max_workers=1)
    try:
        assert pool._workers == 1
    finally:
        pool.close(wait=True)


def test_queued_burst_grows_pool_before_warm_worker_dequeues(monkeypatch):
    waiting = Event()
    dequeue = Event()
    all_started = Event()
    complete = Event()

    class DelayedQueue(Queue):
        def get(self, *args, **kwargs):
            waiting.set()
            assert dequeue.wait(3)
            return super().get(*args, **kwargs)

    monkeypatch.setattr(warm_pool, "queue", SimpleNamespace(Queue=DelayedQueue))
    pool = WarmThreadPool(warm=1, max_workers=3)
    started = Queue()

    def task():
        started.put(None)
        if started.qsize() == 3:
            all_started.set()
        assert complete.wait(3)

    try:
        assert waiting.wait(2)
        for _ in range(3):
            pool.submit(task)
        dequeue.set()
        assert all_started.wait(2)
    finally:
        dequeue.set()
        complete.set()
        pool.close(wait=True)


def test_rejected_submission_cannot_run_after_worker_creation_failed(monkeypatch):
    pool = WarmThreadPool(warm=1, max_workers=2)
    release = Event()
    ran = Event()

    def unavailable():
        raise RuntimeError("cannot start thread")

    try:
        pool.submit(lambda: release.wait(3))
        monkeypatch.setattr(pool, "_spawn_locked", unavailable)
        with pytest.raises(RuntimeError, match="cannot start thread"):
            pool.submit(ran.set)
    finally:
        release.set()
        pool.close(wait=True)
    assert not ran.is_set()
