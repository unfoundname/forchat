"""Contracts used by the execution mixins. The runtime owns the actual state."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Mapping
    from contextlib import AbstractContextManager
    from pathlib import Path
    from typing import Any, Protocol

    from .scheduler import Scheduler
    from .store import EventLog
    from .types import WorkerInstance

    class WorkflowView(Protocol):
        @property
        def base_dir(self) -> Path: ...
        def to_dict(self) -> dict: ...
        @property
        def name(self) -> str: ...
        @property
        def workers(self) -> Mapping[str, Any]: ...
        @property
        def limits(self) -> Mapping[str, Any]: ...

    class ExecutionHost(Protocol):
        """Data and callbacks supplied to the execution loop by the composition root."""

        @property
        def wf(self) -> WorkflowView: ...
        log: EventLog
        dir: Path
        workers: dict[str, WorkerInstance]
        scheduler: Scheduler
        providers: Any
        workspace: Any
        worktree_factory: Callable[..., Any] | None
        isolation: Any
        process_workers: bool
        request_budget: Any
        on_delta: Callable[[str, bool], None] | None
        external: dict[str, tuple[dict, Any]]
        guard: Callable[..., str | None] | None
        skill_loader: Callable[[str], str | None] | None
        compact_summarizer: Callable[[list[dict]], str] | None
        spawn_process: Callable[..., Any] | None
        remote_executor: Callable[..., dict] | None

        run_deadline: float | None
        total_tokens: int
        max_total_tokens: int
        _budget_tripped: bool
        _total_budget_logged: bool
        _hard_stopped: bool
        _hard_workers: set[str]
        _root_id: str | None
        _first_turn_recovery: Any
        _live_messages: dict[str, list[dict]]
        _live_outputs: dict[str, str]
        _round_limits: dict[str, int]
        _lock: threading.RLock
        _futures: dict[str, Any]
        _scheduled_owner: threading.local
        _stop_events: dict[str, threading.Event]
        _continuation_cancelled: threading.Event
        _dispatched_parents: set[str]

        def _before_step(self, worker, tpl, round_no: int, *, background=False) -> str: ...
        def _round_mode(
            self, worker, messages, round_no, limit, grace, reported
        ) -> tuple[str, bool]: ...
        def _resume_pending(self, worker, tpl): ...
        def _restart_messages(self, worker, messages) -> list[dict]: ...

        def _beat(self, worker_id: str) -> None: ...
        def _charge_total(self, tokens: int, cost_usd: float | None = None) -> None: ...
        @staticmethod
        def _charge_worker_wall(worker: WorkerInstance) -> None: ...
        def _deadline_exceeded(self) -> bool: ...
        def _finish(
            self, worker: WorkerInstance, reason: str, reported: bool, last_text: str = ""
        ) -> None: ...
        def _hard_stop_worker(self, worker: WorkerInstance, scope: str, limit: int) -> None: ...
        def _hard_worker_limit(self, tpl) -> int: ...
        def _initial_messages(self, worker: WorkerInstance, tpl: Any) -> list[dict]: ...
        def _inject_mailbox(self, worker: Any, messages: list[dict]) -> None: ...
        def _model_stream(self, worker, messages, tools, stop_event): ...
        def _prepare_worker_workspace(self, worker: Any) -> bool: ...
        def _request_tools(self, tpl: Any, worker: WorkerInstance) -> list[dict]: ...
        def _run_child_worker(self, worker: WorkerInstance, resume: dict | None = None) -> None: ...
        def _run_hooks(self, worker: WorkerInstance, when: str) -> None: ...
        def _run_worker(
            self, worker: Any, resume: dict | None = None, run_hooks: bool = True
        ) -> None: ...
        def _save_worker_state(
            self, worker: WorkerInstance, messages: list[dict], round_no: int, reported: bool
        ) -> None: ...
        def _submit_recovered_children(self): ...
        def _trim_context(
            self, worker: WorkerInstance, messages: list[dict], rnd: int = 0
        ) -> None: ...
        def _truncation_notice(self, worker, template, *, attempt=1): ...
        def _wait_time_remaining(
            self, worker: WorkerInstance, wait_deadline: float
        ) -> tuple[float, str]: ...
        def _worker_execution(self, worker) -> AbstractContextManager: ...
        def _worker_interrupt_reason(self, worker: WorkerInstance) -> str | None: ...
        def round_limit(self, template): ...
        def stop_all(self) -> int: ...
else:
    ExecutionHost = object
