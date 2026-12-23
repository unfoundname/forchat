"""Worker submission with the shared global worker limiter."""
from __future__ import annotations

from concurrent.futures import Future
from typing import Any

from ..secrets_runtime import redact_secrets
from .runtime_host import ExecutionHost
from .types import WorkerInstance


class SubmitMixin(ExecutionHost):
    def _cancel_queued_workers(self):
        with self._lock:
            queued = [future for wid, future in self._futures.items() if self.workers[wid].status == "queued"]
        for future in queued:
            future.cancel()

    def _waiting_for_children(self, worker: WorkerInstance):
        def cannot_continue():
            if self._continuation_cancelled.is_set() or self._hard_stopped or self._deadline_exceeded():
                return True
            # A stopped inline child returns control to its still-runnable owner.
            return (worker is getattr(self._scheduled_owner, "worker", None)
                    and self._worker_interrupt_reason(worker) is not None)

        return self.scheduler.waiting(cannot_continue)

    def _submit(self, child: Any, resume: dict | None = None, completion: Future | None = None) -> None:
        completion = completion if completion is not None else Future()
        with self._lock:
            self._futures[child.id] = completion
            if completion.cancelled():
                child.status = "killed"
                return
            child.status = "queued"
        self.log.append("worker_queued", worker_id=child.id,
                        delivery=child.delivery,
                        pending=self.scheduler.stats()["pending"] + 1,
                        max_concurrent=self.scheduler.max_concurrent)
        def execute():
            if completion.set_running_or_notify_cancel():
                self._scheduled_owner.worker = child
                try:
                    return self._run_child_worker(child, resume)
                finally:
                    self._scheduled_owner.worker = None
            self._finish(child, "stopped", reported=False)

        try:
            future = self.scheduler.submit(execute)
        except Exception as exc:
            if not completion.done():
                completion.set_exception(exc)
            raise

        if child.parent_id:
            self._dispatched_parents.add(child.parent_id)

        def finished(actual):
            if actual.cancelled():
                self._finish(child, self._worker_interrupt_reason(child) or "stopped", reported=False)
            if not completion.done():
                if actual.cancelled():
                    completion.cancel()
                elif actual.exception() is not None:
                    error = actual.exception()
                    if child.status == "queued":
                        self._finish(child, "submission_failed", reported=False, last_text=redact_secrets(str(error)))
                    completion.set_exception(error)
                else:
                    completion.set_result(actual.result())

        completion.add_done_callback(lambda logical: future.cancel() if logical.cancelled() else None)
        future.add_done_callback(finished)
