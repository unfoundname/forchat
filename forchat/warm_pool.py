"""Small elastic thread pool with pre-warmed workers.

Runs are long-lived, so a fixed ThreadPoolExecutor would let a few heavy runs
block every new run. This pool keeps idle warm threads, hands each submitted
task to one worker, and grows elastically up to max_workers when all are busy.
"""
from __future__ import annotations

import logging
import queue
import threading
from typing import Callable


logger = logging.getLogger(__name__)


class WarmThreadPool:
    def __init__(self, warm: int = 2, max_workers: int = 32) -> None:
        self._queue: queue.Queue[Callable[[], None] | None] = queue.Queue()
        self._lock = threading.Lock()
        self._outstanding = 0
        self._workers = 0
        self._max_workers = max(1, max_workers)
        self._closed = False
        for _ in range(min(max(0, warm), self._max_workers)):
            self._spawn()

    def submit(self, task: Callable[[], None]) -> None:
        with self._lock:
            if self._closed:
                raise RuntimeError("thread pool is closed")
            if self._outstanding >= self._workers and self._workers < self._max_workers:
                self._spawn_locked()
            self._queue.put(task)
            self._outstanding += 1

    def _spawn(self) -> None:
        with self._lock:
            self._spawn_locked()

    def _spawn_locked(self) -> None:
        thread = threading.Thread(target=self._work, name=f"warm-pool-{self._workers + 1}", daemon=True)
        thread.start()
        self._workers += 1

    def _work(self) -> None:
        while True:
            task = self._queue.get()
            if task is None:
                self._queue.task_done()
                break
            try:
                task()
            except Exception:
                logger.exception("Warm thread task failed")
            finally:
                with self._lock:
                    self._outstanding -= 1
                self._queue.task_done()

    def close(self, wait: bool = False) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            workers = self._workers
        for _ in range(workers):
            self._queue.put(None)
        if wait:
            self._queue.join()
