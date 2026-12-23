"""RunManager queue/launch lifecycle kept separate from read/query APIs."""
from __future__ import annotations

import logging
from contextlib import contextmanager

from .memory_job import close as close_memory_job
from .run_scheduler import RunScheduler, RunTicket

logger = logging.getLogger(__name__)


@contextmanager
def _cleanup_step(runtime, name: str):
    try:
        yield
    except Exception:
        logger.exception("Run %s cleanup failed during %s", runtime.dir.name, name)


class RunQueueMixin:
    def _init_run_queue(self, max_active: int, max_per_workflow: int) -> None:
        self._scheduler = RunScheduler(max_active, max_per_workflow)
        self._cancelled: set[str] = set()

    def _add_run(self, ticket: RunTicket) -> str:
        with self._lock:
            self._scheduler.add(ticket)
            self._cancelled.discard(ticket.id)
            self._running.discard(ticket.id)
        self._dispatch_runs()
        return self._queued_state(ticket.id) or "queued"

    def _dispatch_runs(self) -> None:
        with self._lock:
            while ready := self._scheduler.take_ready():
                refused = False
                for ticket in ready:
                    try:
                        self._pool.submit(lambda item=ticket: self._run_ticket(item))
                    except Exception:
                        with _cleanup_step(ticket.runtime, "record_rejected_continuation"):
                            self._cancel_resume_input(ticket)
                        self._scheduler.finish(ticket)
                        self._retire_unstarted_locked(ticket, reason="pool_submission_failed")
                        refused = True
                if not refused:
                    break

    def _close_runtime_job(self, runtime) -> None:
        for name in ("release_secrets", "release_execution_reservation"):
            release = getattr(runtime, name, None)
            if release is not None:
                with _cleanup_step(runtime, name):
                    release()
        routes = getattr(runtime, "worker_models", None)
        if routes:
            with _cleanup_step(runtime, "close_models"):
                routes.close()
        job = getattr(runtime, "memory_job", None)
        if job is not None:
            with _cleanup_step(runtime, "close_memory_job"):
                close_memory_job(job)
        journal = getattr(runtime, "log", None)
        if journal is not None:
            with _cleanup_step(runtime, "close_event_log"):
                journal.close()

    @staticmethod
    def _cancel_resume_input(ticket: RunTicket) -> None:
        if ticket.resume_input is not None:
            worker_id, sequence = ticket.resume_input
            ticket.runtime.log.append("user_steering_cancelled", worker_id=worker_id, input_seq=sequence)

    def _cancel_queued_locked(self, run_id: str) -> RunTicket | None:
        """Caller already holds RunManager._lock."""
        if run_id in self._running:
            return None
        reserved = self._scheduler.active.get(run_id)
        ticket = reserved or next((item for item in self._scheduler.queued if item.id == run_id), None)
        if ticket is None:
            return None
        # Persist the withdrawal before acknowledging cancellation or releasing the run lease.
        self._cancel_resume_input(ticket)
        if reserved is not None:
            self._scheduler.finish(ticket)
        else:
            self._scheduler.cancel(run_id)
        self._retire_unstarted_locked(ticket, reason="cancelled_before_start")
        return ticket

    def _retire_unstarted_locked(self, ticket: RunTicket, *, reason: str) -> None:
        self._cancelled.add(ticket.id)
        runtime = self._runtimes.pop(ticket.id, None)
        if runtime is not None:
            if ticket.resume_options is None:
                with _cleanup_step(runtime, "record_queued_cancellation"):
                    runtime.log.append("run_finished", status="cancelled", workers=0, total_tokens=0,
                                       elapsed=0, reason=reason)
            self._close_runtime_job(runtime)

    def _run_ticket(self, ticket: RunTicket) -> None:
        with self._lock:
            if self._scheduler.active.get(ticket.id) is not ticket:
                return  # Paused or cancelled while the pool was still holding this callback.
            self._running.add(ticket.id)
        try:
            if ticket.resume_options is None:
                if ticket.initial_messages:
                    ticket.runtime.start(ticket.goal, initial_messages=ticket.initial_messages)
                else:
                    ticket.runtime.start(ticket.goal)
            else:
                ticket.runtime.auto_resume(ticket.goal, **ticket.resume_options)
        finally:
            try:
                self._close_runtime_job(ticket.runtime)
                # Keep the captured workspace available for replay and acceptance.
                # Final status becomes visible only after the report and callback.
                with _cleanup_step(ticket.runtime, "write_run_report"):
                    from .run_report import write_run_report

                    write_run_report(ticket.runtime.dir)
                if insights := getattr(self, "run_insights", None):
                    # The callback may start another run before the next UI poll.
                    with _cleanup_step(ticket.runtime, "index_run"):
                        insights.index_run(ticket.runtime.dir)
                if ticket.on_finished is not None:
                    ticket.on_finished(ticket.runtime.dir)
            finally:
                with self._lock:
                    self._scheduler.finish(ticket)
                    self._running.discard(ticket.id)
                    self._runtimes.pop(ticket.id, None)
                    if len(self._runtimes) > self.keep_runtimes:
                        for stale in sorted(self._runtimes)[: len(self._runtimes) - self.keep_runtimes]:
                            self._runtimes.pop(stale, None)
                self._dispatch_runs()

    def _queued_state(self, run_id: str) -> str | None:
        with self._lock:
            for ticket in self._scheduler.queued:
                if ticket.id == run_id:
                    return "paused" if ticket.paused else "queued"
            if run_id in self._scheduler.active:
                return "running" if run_id in self._running else "queued"
            if run_id in self._cancelled:
                return "cancelled"
        return None

    def pause(self, run_id: str) -> bool | None:
        with self._lock:
            if self._scheduler.pause(run_id):
                return True
            ticket = self._scheduler.active.get(run_id)
            if ticket is None:
                return False if (self.runs_root / run_id).is_dir() else None
            if run_id in self._running:
                return ticket.runtime.pause_all()
            self._scheduler.defer(ticket)
        self._dispatch_runs()
        return True

    def resume(self, run_id: str, *, active_only: bool = False, interrupted_only: bool = False,
               balance_checkpoint=None, network_checkpoint=None, **options) -> bool | None:
        if balance_checkpoint is not None or network_checkpoint is not None:
            from .run_continuation import resume_after_interruption
            if active_only or interrupted_only or options or (balance_checkpoint and network_checkpoint):
                raise ValueError("中断只能按原工作流恢复")
            if network_checkpoint is not None:
                return resume_after_interruption(self, run_id, "network_interrupted", network_checkpoint)
            return resume_after_interruption(self, run_id, "balance_required", balance_checkpoint)
        resumed = None
        with self._lock:
            active = self._scheduler.active.get(run_id)
            queued = any(ticket.id == run_id for ticket in self._scheduler.queued)
            if interrupted_only and (active is not None or queued):
                return False
            if queued or (active is not None and run_id not in self._running):
                if options:
                    raise ValueError("queued pause/resume takes no options; a new stage requires an ended run")
                resumed = self._scheduler.resume(run_id)
            elif active is not None:
                if options:
                    raise ValueError("active pause/resume takes no options; use message for steering")
                return active.runtime.resume_all()
        if resumed is not None:
            if resumed:
                self._dispatch_runs()
            return resumed and self._queued_state(run_id) != "cancelled"
        # A project pause toggle must never start another delivery when a run
        # finishes between the UI/tool's status read and this locked lookup.
        return False if active_only else self._resume_finished(run_id, interrupted_only=interrupted_only, **options)

    def queue_snapshot(self) -> dict:
        with self._lock:
            return self._scheduler.snapshot(self._running)
