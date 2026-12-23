"""Admission for asynchronous workers. A coordinator lends its slot while joining."""
from __future__ import annotations

import sys
import threading
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from typing import Any, Callable


class Scheduler:
    def __init__(self, max_concurrent: int = 2, limiter=None) -> None:
        self.max_concurrent = max(1, int(max_concurrent))
        self._limiter = limiter
        # Admission below bounds execution. Only parked coordinators need extra threads.
        self._pool = ThreadPoolExecutor(max_workers=sys.maxsize, thread_name_prefix="worker")
        self._condition = threading.Condition()
        self._local = threading.local()
        self._queue: deque[tuple[Future, Callable]] = deque()
        self._slots = 0
        self._parked = 0
        self._returning = 0
        self._retrying = False
        self._closed = False
        self.running = self.pending = self.peak = self.submitted = 0

    def submit(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future:
        future: Future = Future()
        with self._condition:
            if self._closed:
                raise RuntimeError("cannot schedule new futures after shutdown")
            # Waiting parents lend their slots, so descendants need no depth
            # priority. Admit ready work in the order it reached this run.
            self._queue.append((future, partial(fn, *args, **kwargs)))
            self.submitted += 1
            self.pending += 1
            future.add_done_callback(self._cancelled)
        failed = self._dispatch()
        for rejected, error in failed:
            if rejected is future:
                raise error
        return future

    def _cancelled(self, future):
        if future.cancelled():
            with self._condition:
                self.pending -= 1
                self._condition.notify_all()

    def _dispatch(self, granted=False):
        failed: list[tuple[Future, BaseException]] = []
        with self._condition:
            while self._queue and self._slots + self._returning < self.max_concurrent:
                if self._queue[0][0].cancelled():
                    self._queue.popleft()
                    continue
                if not granted and self._limiter is not None and not self._limiter.acquire(timeout=0):
                    if not self._retrying:
                        retry = threading.Thread(target=self._retry_admission, daemon=True,
                                                 name="worker-admission")
                        try:
                            retry.start()
                        except (RuntimeError, OSError) as exc:
                            future, _ = self._queue.popleft()
                            self._refuse(future, exc, failed)
                            continue
                        self._retrying = True
                    break
                granted = False
                future, job = self._queue.popleft()
                self._slots += 1
                admitted = threading.Event()
                try:
                    self._pool.submit(self._execute, future, job, admitted)
                    admitted.set()
                except (RuntimeError, OSError) as exc:
                    # An executor can retain a callback even if starting its thread fails.
                    self._slots -= 1
                    if self._limiter is not None:
                        self._limiter.release()
                    self._refuse(future, exc, failed)
            if granted:
                self._limiter.release()
            self._condition.notify_all()
        # Completion callbacks can take runtime locks and submit new work.
        for future, error in failed:
            future.set_exception(error)
        return failed

    def _refuse(self, future, error, failed):
        self.submitted -= 1
        if future.set_running_or_notify_cancel():
            self.pending -= 1
            failed.append((future, error))

    def _admission_idle(self):
        with self._condition:
            while self._queue and self._queue[0][0].cancelled():
                self._queue.popleft()
            return not self._queue or self._slots + self._returning >= self.max_concurrent

    def _wait_for_global_slot(self, cancelled):
        wait = getattr(self._limiter, "acquire_until", None)
        if wait is not None:
            return wait(cancelled)
        # Custom limiters may only implement the semaphore interface.
        while not cancelled():
            if self._limiter.acquire(timeout=0.05):
                return True
        return False

    def _retry_admission(self):
        # A backlogged run gets one place in the shared admission queue.
        while True:
            with self._condition:
                if self._admission_idle():
                    self._retrying = False
                    self._condition.notify_all()
                    return
            granted = self._wait_for_global_slot(self._admission_idle)
            self._dispatch(granted)

    def _execute(self, future, job, admitted):
        with self._condition:
            if not admitted.is_set():
                return
            started = future.set_running_or_notify_cancel()
            if started:
                self.pending -= 1
                self.running += 1
                self.peak = max(self.peak, self.running)
        error = None
        try:
            if started:
                self._local.has_slot = True
                try:
                    value = job()
                except BaseException as exc:
                    error = exc
        finally:
            with self._condition:
                if started and self._local.has_slot:
                    self.running -= 1
                    self._release_slot()
                elif not started:
                    self._release_slot()
                self._local.has_slot = False
        if started:
            if error is None:
                future.set_result(value)
            else:
                future.set_exception(error)
        self._dispatch()

    def _release_slot(self):
        self._slots -= 1
        if self._limiter is not None:
            self._limiter.release()
        self._condition.notify_all()

    @contextmanager
    def waiting(self, stopping):
        if not getattr(self._local, "has_slot", False):
            yield
            return
        with self._condition:
            self._local.has_slot = False
            self.running -= 1
            self._parked += 1
            self._release_slot()
        try:
            self._dispatch()
            yield
        finally:
            with self._condition:
                self._returning += 1
                while self._slots >= self.max_concurrent and not stopping():
                    self._condition.wait(timeout=0.05)
                reserved = not stopping()
                if reserved:
                    self._slots += 1
                self._returning -= 1
            acquired = reserved and (self._limiter is None or self._wait_for_global_slot(stopping))
            with self._condition:
                if acquired:
                    self.running += 1
                    self.peak = max(self.peak, self.running)
                    self._local.has_slot = True
                elif reserved:
                    self._slots -= 1
                self._parked -= 1
                self._condition.notify_all()
            self._dispatch()

    def shutdown(self) -> None:
        with self._condition:
            self._condition.wait_for(lambda: not self._queue and not self._slots and not self._parked
                                     and not self._retrying)
            self._closed = True
            self._condition.notify_all()
        self._pool.shutdown(wait=True)

    def stats(self, *, capacity=False) -> dict[str, int]:
        with self._condition:
            result = dict(max_concurrent=self.max_concurrent, submitted=self.submitted,
                          running=self.running, pending=self.pending, peak_running=self.peak)
            if capacity:
                available = self.max_concurrent - self._slots - self._returning
                if self._limiter is not None:
                    available = min(available, self._limiter.max_workers - self._limiter.active)
                result["available"] = max(0, available)
            return result
