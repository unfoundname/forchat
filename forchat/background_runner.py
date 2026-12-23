"""Execute local checkpointed jobs in an existing host or a standalone runner."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sqlite3
import threading
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from .background_jobs import BackgroundJobs, JobStep
from .primitives.store import execution_lock


Step = Callable[[dict, dict], JobStep]


def _heartbeat(jobs: BackgroundJobs, owner: str, finished: threading.Event) -> None:
    while not finished.wait(1):
        try:
            jobs.heartbeat(owner)
        except sqlite3.OperationalError:
            logging.getLogger(__name__).warning("Could not update background runner heartbeat", exc_info=True)


def _run_step(jobs: BackgroundJobs, owner: str, claimed: dict, handlers: Mapping[str, Step]) -> None:
    handler = handlers.get(claimed["kind"])
    if handler is None:
        jobs.fail_step(owner, claimed["id"], "任务扩展当前不可用")
        return
    try:
        step = handler(claimed["payload"], claimed["checkpoint"])
        if not isinstance(step, JobStep):
            raise TypeError("background job handler must return JobStep")
        jobs.commit_step(owner, claimed["id"], step)
    except Exception as exc:
        jobs.fail_step(owner, claimed["id"], f"任务步骤执行失败（{type(exc).__name__}）")


def serve(profile: Path | str, handlers: Mapping[str, Step], *,
          stop: threading.Event | None = None, interval: float = 0.12, until_idle: bool = False) -> bool:
    """Run bounded, replayable steps. Only committed checkpoints survive interruption."""
    jobs = BackgroundJobs(profile)
    stop = stop if stop is not None else threading.Event()
    owner = uuid4().hex
    finished = threading.Event()
    heartbeat = threading.Thread(target=_heartbeat, args=(jobs, owner, finished), name="background-heartbeat")
    with ExitStack() as stack:
        try:
            stack.enter_context(execution_lock(jobs.root))
        except RuntimeError:
            if until_idle:
                return False
            raise
        jobs.start_runner(owner, os.getpid())
        try:
            heartbeat.start()
            while not stop.is_set():
                claimed = jobs.claim_step(owner, tuple(handlers) if until_idle else None)
                if claimed is not None:
                    _run_step(jobs, owner, claimed, handlers)
                elif until_idle:
                    break
                stop.wait(interval if claimed is not None else max(0.35, interval))
        finally:
            finished.set()
            if heartbeat.is_alive():
                heartbeat.join()
            jobs.stop_runner(owner)
    return True


class OnDemandRunner:
    """Drain the persistent queue on demand; coalesce arrivals during a drain."""

    def __init__(self, profile: Path, handlers: Mapping[str, Step]):
        self.profile = profile
        self.handlers = handlers
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._requested = False

    def wake(self) -> None:
        with self._lock:
            if self._stop.is_set():
                return
            self._requested = True
            if self._thread is None:
                self._thread = threading.Thread(target=self._drain, name="project-jobs", daemon=True)
                self._thread.start()

    def _drain(self) -> None:
        retry_delay = 1.0
        while True:
            with self._lock:
                if not self._requested or self._stop.is_set():
                    self._thread = None
                    return
                self._requested = False
            try:
                jobs = BackgroundJobs(self.profile)
                while not self._stop.is_set() and any(jobs.has_work(kind) for kind in self.handlers):
                    if serve(self.profile, self.handlers, stop=self._stop, until_idle=True):
                        break
                    self._stop.wait(1)
                retry_delay = 1.0
            except (sqlite3.OperationalError, OSError):
                logging.getLogger(__name__).warning("Retrying pending project jobs", exc_info=True)
                if not self._stop.wait(retry_delay):
                    with self._lock:
                        self._requested = True
                    retry_delay = min(retry_delay * 2, 30)
            except Exception:
                logging.getLogger(__name__).exception("Could not run pending project jobs")

    def close(self) -> None:
        with self._lock:
            self._stop.set()
            thread = self._thread
        if thread is not None:
            thread.join()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True)
    options = parser.parse_args()
    from .code_audit import step

    stop = threading.Event()
    for kind in (signal.SIGINT, signal.SIGTERM):
        signal.signal(kind, lambda *_: stop.set())
    try:
        serve(options.profile, {"forchat-code-audit": step}, stop=stop)
    except RuntimeError as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
