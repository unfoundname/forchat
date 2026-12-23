"""Global worker-slot limiter.

RunManager shares execution slots across runs. Queued jobs and coordinators
parked in wait_workers leave those slots available for runnable workers.
"""
from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable


class WorkerLimiter:
    def __init__(self, max_workers: int = 100) -> None:
        self.max_workers = max(1, int(max_workers))
        self._lock = threading.Lock()
        self._active = 0
        self._waiters: deque[threading.Event] = deque()

    def acquire(self, timeout: float | None = None) -> bool:
        return self._acquire(timeout, None)

    def acquire_until(self, cancelled: Callable[[], bool]) -> bool:
        """Keep the waiter's FIFO position until a slot is released or demand ends."""
        return self._acquire(None, cancelled)

    def _acquire(self, timeout: float | None, cancelled: Callable[[], bool] | None) -> bool:
        if cancelled is not None and cancelled():
            return False
        with self._lock:
            if self._active < self.max_workers:
                self._active += 1
                return True
            if timeout == 0:
                return False
            ready = threading.Event()
            self._waiters.append(ready)

        acquired = False
        try:
            if cancelled is None:
                acquired = ready.wait(timeout)
            else:
                while not cancelled():
                    if ready.wait(0.05):
                        acquired = True
                        break
            return acquired
        finally:
            if not acquired:
                with self._lock:
                    if ready.is_set():
                        self._release_locked()
                    else:
                        self._waiters.remove(ready)

    def release(self) -> None:
        with self._lock:
            self._release_locked()

    def _release_locked(self) -> None:
        if self._active == 0:
            raise ValueError("released an unoccupied worker slot")
        if self._waiters:
            self._waiters.popleft().set()
        else:
            self._active -= 1

    @property
    def active(self) -> int:
        with self._lock:
            return self._active
