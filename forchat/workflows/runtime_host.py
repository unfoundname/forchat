"""Type contract for the workflow mixins combined into Runtime."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable
    from concurrent.futures import Future
    from pathlib import Path
    from typing import Any, Protocol

    from ..primitives.mailbox import Mailbox
    from ..primitives.runtime_host import ExecutionHost
    from ..primitives.task_board import TaskBoard
    from ..primitives.types import Report, WorkerInstance
    from .definition import WorkerTemplate, WorkflowDef

    class WorkflowHost(ExecutionHost, Protocol):
        wf: WorkflowDef
        state: dict[str, Any]
        state_path: Path
        facts_dir: Path
        secret_values: dict[str, str]
        worktrees: list[Any]
        shared_workspace: bool
        relative_root_prompt: bool
        allow_host_paths: bool
        worker_context: Callable[[str], Any] | None
        worker_limiter: Any
        before_finish: Callable[..., str] | None
        root_pass_guard: Callable[..., str] | None
        refresh_check_scope: Callable | None
        cancel_processes: Callable[[str], Any] | None
        pricing: Any
        started_at: float
        max_workers: int
        max_depth: int
        max_total_hard_tokens: int
        total_cost_usd: float
        contract_violation_count: int
        hard_stop_count: int
        root_ready: threading.Event
        _run_active: bool
        _pause_event: threading.Event
        _active_joins: dict[str, tuple[str, frozenset[str]]]
        _beats: dict[str, float]
        _board: TaskBoard
        _elapsed_before: float
        _executions: dict[str, Any]
        _fixed_check_scopes: dict
        _followups: dict[str, Any]
        _input_seq: int
        _interrupted: list[str]
        _mailboxes: dict[str, Mailbox]
        _restored: list[str]
        _saved_input_seq: dict[str, int]
        _seq: int
        _spawn_keys: dict[str, str]
        _stuck_reported: set[str]
        _suspect_workers: set[str]
        _unstarted_workers: set[str]
        _recovering_children: tuple[WorkerInstance, ...]

        def _active_worker_count(self, exclude=None) -> int: ...
        def _allocation_blocker(self, template, parent, depth): ...
        def _cancel_queued_workers(self): ...
        def _check_coverage(
            self, surface_path: str | None = None, *, worker: WorkerInstance | None = None
        ) -> str | None: ...
        def _create_worker(
            self,
            template: str,
            task: str,
            parent: WorkerInstance | None,
            depth: int,
            scope: list[str] | None = None,
            dedupe_key: str | None = None,
            check_scope: dict | None = None,
            dispatch_preflight: dict | None = None,
            inherited_messages: list[dict] | None = None,
            facts_owner: str = "",
            dispatch_sha256: str | None = None,
            worktree_ref: str = "",
            parent_plan: dict | None = None,
        ) -> WorkerInstance | None: ...
        def _drain_mailbox(self, worker_id: str) -> list[dict[str, Any]]: ...
        def _fallback_report(self, worker: WorkerInstance, text: str) -> Report: ...
        def _init_pause(self) -> None: ...
        def _is_control_sender(self, worker: Any, sender: str) -> bool: ...
        def _mailbox(self, worker_id: str) -> Mailbox: ...
        def _mailbox_size(self, worker_id: str, *, urgent_only=False) -> int: ...
        def _notify_interrupted_owner(self, worker, reason): ...
        def _prepare_resume(self, worker, *, message=None, new_delivery=False, new_task=None): ...
        def _queue_input(
            self,
            worker: Any,
            text: str,
            *,
            kind="message",
            sender="host",
            command_plan=None,
            request_id=None,
            followup_scope=None,
        ) -> dict: ...
        def _request_active_stops(self) -> int: ...
        def _request_stop(self, worker_id): ...
        def _resource_line(self) -> str: ...
        def _restored_notes(self, worker): ...
        def _reuse_child(
            self, parent, template, child_template, task, key, preview, wait, args=None
        ): ...
        def _review_readiness(self, worker, template, reviewer): ...
        def _run_worker_inner(
            self, worker: WorkerInstance, resume: dict | None = None, run_hooks: bool = True
        ) -> None: ...
        def _save_state(self) -> None: ...
        def _soft_budget_exhausted(self) -> bool: ...
        def _start_watchdog(self) -> threading.Event: ...
        def _submit(
            self, child: Any, resume: dict | None = None, completion: Future | None = None
        ) -> None: ...
        def _tool_check_contract_coverage(
            self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict
        ) -> str: ...
        def _tool_compress(self, worker, template, args, *, messages): ...
        def _tool_decide_contract_change(
            self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict
        ) -> str: ...
        def _tool_inspect_worker(
            self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict
        ) -> str: ...
        def _tool_propose_contract_change(
            self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict
        ) -> str: ...
        def _tool_read_contracts(
            self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict
        ) -> str: ...
        def _tool_report(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str: ...
        def _tool_send_worker(self, worker: Any, tpl: Any, args: dict) -> str: ...
        def _tool_spawn(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str: ...
        def _tool_spawn_batch(
            self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict, *, collect=False
        ) -> str: ...
        def _tool_verify_contract(
            self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict
        ) -> str: ...
        def _tool_wait_workers(
            self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict
        ) -> str: ...
        def _tool_write_contract(
            self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict
        ) -> str: ...
        def _validate_service_bindings(self, target=None): ...
        def _verify_contracts(
            self,
            worker: WorkerInstance,
            tpl: WorkerTemplate,
            only: str | None = None,
            *,
            hash_only: list[str] | None = None,
        ) -> str | None: ...
        def _waiting_for_children(self, worker): ...
        def append_plan_history(self, worker_id: str, plan: dict[str, Any]) -> None: ...
        def force_stop(self, worker_id: str, *, expected_delivery=None) -> bool: ...
        @property
        def interrupted(self) -> list[str]: ...
        def load_notes(self, worker_id: str) -> dict[str, Any]: ...
        def load_plan(self, worker_id: str) -> dict[str, Any]: ...
        def load_plan_history(self, worker_id: str) -> list[dict[str, Any]]: ...
        def load_worker_state(self, worker_id: str) -> dict[str, Any] | None: ...
        def post_message(
            self,
            worker_id: str,
            text: str,
            sender: str = "host",
            *,
            after_delivery: int | None = None,
            command_plan=None,
            check_revision=None,
            progress_only=False,
            acceptance_cases=None,
        ) -> bool: ...
        def resources(self) -> dict[str, Any]: ...
        def save_notes(self, worker_id: str, notes: dict[str, Any]) -> None: ...
        def save_plan(self, worker_id: str, plan: dict[str, Any]) -> None: ...
else:
    WorkflowHost = object
