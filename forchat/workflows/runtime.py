"""Runtime：把原语组装成一次运行。它只做"执行"，不含任何业务。

一个 Runtime = 一个 run 目录 + 一棵 worker 树 + 一个执行循环。
工作流组织派发与验收。Worker 的事件、资源与执行循环保留在原语层。

    runtime_state.py   续跑恢复、plan、执行快照、metrics
    runtime_prompt.py  初始消息与兜底报告
    runtime_tools.py   工具分发与运行时工具
    primitives/runtime_worker.py  单个 worker 的会话循环（唯一执行循环）
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..primitives.environment import LocalDevelopment
from ..primitives.mailbox import Mailbox
from ..primitives.runtime_compact import CompactMixin
from ..primitives.runtime_disk import DiskGuardMixin
from ..primitives.runtime_pause import PauseMixin
from ..primitives.runtime_remote import RemoteMixin
from ..primitives.runtime_resources import log_resource_limits
from ..primitives.runtime_submit import SubmitMixin
from ..primitives.runtime_worker import WorkerMixin
from ..primitives.scheduler import Scheduler
from ..primitives.schema import ContractError, text
from ..primitives.store import EventLog
from ..primitives.task_board import TaskBoard, change
from ..primitives.types import Budget, WorkerInstance
from ..primitives.workspace import (
    delivery_output_fields,
    effective_scope,
    scope_grant_problem,
    worker_root,
)
from .definition import WorkflowDef
from .policy import WorkflowBehavior
from .report_guard import ReportMixin
from .review import bind_review
from .runtime_acceptance import fixed_dispatch_preflight, freeze_check_scopes
from .runtime_batch import BatchMixin
from .runtime_contracts import ContractMixin
from .runtime_followup import FollowupMixin
from .runtime_isolation import IsolationMixin
from .runtime_lifecycle import LifecycleMixin
from .runtime_mailbox import MailboxMixin
from .runtime_prompt import PromptMixin
from .runtime_state import StateMixin
from .runtime_tool_specs import ToolSpecsMixin
from .runtime_tools import ToolsMixin


class Runtime(WorkflowBehavior, ReportMixin, LifecycleMixin, FollowupMixin, MailboxMixin, StateMixin, PromptMixin, BatchMixin, ToolSpecsMixin, ToolsMixin, CompactMixin, ContractMixin, PauseMixin, DiskGuardMixin, IsolationMixin, SubmitMixin, WorkerMixin, RemoteMixin):

    def __init__(
        self,
        workflow: WorkflowDef,
        provider: Any,
        run_dir: Path | str,
        model: str = "fake",
        max_concurrent: int | None = None,
        external_tools: dict[str, tuple[dict, Any]] | None = None,
        skill_loader: Callable[[str], str | None] | None = None,
        guard: Callable[[str, str], str | None] | None = None,
        pricing: Any | None = None,
        facts_dir: Path | str | None = None,
        compact_summarizer: Callable[[list[dict]], str] | None = None,
        providers=None,
        stream_factory: Callable[..., Any] | None = None,
        worker_context: Callable[[str], Any] | None = None,
        cancel_processes: Callable[[str], Any] | None = None,
        process_workers: bool = False,
        spawn_process: Callable[..., Any] | None = None,
        remote_executor: Callable[[dict, Callable[[], bool]], dict] | None = None,
        restore: bool = True,
        isolation: Any | None = None,
        workspace: Any | None = None,
        worktree_factory: Callable[[str], Any] | None = None,
        secrets: dict[str, str] | None = None,
        secret_handles: dict[str, str] | None = None,
        secret_broker: Any | None = None,
        worker_limiter: Any | None = None,
        memory_mb: int | None = None,
        memory_job: Any | None = None,
        disk_limit_mb: int = 0,
        on_delta: Callable[[str, bool], None] | None = None,
        allow_host_paths: bool = False,
        relative_root_prompt: bool = False,
        before_finish: Callable[[Runtime], str] | None = None,
        root_pass_guard: Callable[[Runtime, WorkerInstance], str] | None = None,
        refresh_check_scope: Callable | None = None,
    ) -> None:
        from ..provider_selection import bind_services

        self.wf = workflow
        self.providers = providers or bind_services()
        self._restored_services: dict[str, dict] = {}
        self.provider = provider
        self.model = model
        self.worker_models: Any = None
        self.request_budget: Any = None
        self.on_delta = on_delta
        self.before_finish = before_finish
        self.root_pass_guard = root_pass_guard
        self.refresh_check_scope = refresh_check_scope
        self._live_outputs: dict[str, str] = {}
        self._live_messages: dict[str, list[dict]] = {}
        self._mailboxes: dict[str, Mailbox] = {}
        self._active_joins: dict[str, tuple[str, frozenset[str]]] = {}
        self._input_seq = 0
        self._saved_input_seq: dict[str, int] = {}
        # 可选的请求执行器：把模型调用放进子进程（真正可 kill）；None = 进程内
        self.stream_factory = stream_factory
        # 由装配层注入：标记"当前 worker"以便取消时 kill 它的子进程
        self.worker_context = worker_context
        self.worker_workspace: Callable | None = None
        self.template_history: dict[str, str] = {}
        self.claim_history: dict[str, dict] = {}
        self.cancel_processes = cancel_processes
        # 进程 worker 的启动函数（装配层传 forchat.exec.spawn；原语层不认识具体实现）
        self.spawn_process = spawn_process
        # 分布式执行：装配层注入 remote_executor(payload, cancel) -> result；None = 本地
        self.remote_executor = remote_executor
        # 叶子 worker 是否跑在独立子进程里（真硬中断）；子进程自己不再嵌套
        self.process_workers = process_workers
        self.isolation = isolation
        self.workspace = workspace
        self.allow_host_paths = allow_host_paths
        self.relative_root_prompt = relative_root_prompt
        self.worktree_factory = worktree_factory
        self.worktrees: list[Any] = []
        from ..primitives.secrets import SecretBroker

        self.secret_broker = secret_broker or SecretBroker()
        self.secret_leases: dict[str, Any] = {}
        self.secret_values: dict[str, str] = {}
        for name, value in dict(secrets or {}).items():
            self.secret_broker.put(name, value, scope="run")
            self.secret_leases[name] = self.secret_broker.lease(name, scope="run", ttl_seconds=86400)
        for name, handle in dict(secret_handles or {}).items():
            self.secret_values[name] = self.secret_broker.resolve(handle, scope="run")
        for name, lease in self.secret_leases.items():
            self.secret_values[name] = self.secret_broker.resolve(lease.handle, scope="run")
        self.hooks_enabled = True
        # compact 摘要器：默认用 provider 自己调一次模型；测试/宿主可注入替换
        self.compact_summarizer = compact_summarizer
        # 每个 worker 一份事实文件；默认落在 run 目录，可用 FORCHAT_FACTS_DIR 指到长期存储
        self.facts_dir = Path(facts_dir) if facts_dir else (Path(run_dir) / "facts")
        # name -> (openai spec, caller(raw_arguments_json))
        # 由装配层（tool_bridge）注入；原语层不认识 registry，也不认识任何工具实现
        self.external = dict(external_tools or {})
        # Live bindings stay here. A leaf process can reopen a frozen, read-only
        # reference by digest from the same run directory.
        self.host_bound_tools = self.host_bound_tools.union(
            name for name, (_, invoke) in self.external.items()
            if getattr(invoke, "context_bound", False) and not getattr(invoke, "run_memory_sha256", None))
        # skill 名 -> 正文；同样由装配层注入，原语层不认识 SKILL.md 的格式
        self.skill_loader = skill_loader
        # 执行前护栏：(tool, raw_arguments) -> None 放行 / str 拒绝原因
        self.guard = guard
        # 价目表：只要求有 .cost(model, prompt_tokens, completion_tokens) 方法
        self.pricing = pricing
        self.dir = Path(run_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        from ..automation_media import MediaAccess
        self.log = EventLog(self.dir)
        self.test_media = MediaAccess(self.log)
        self._fixed_check_scopes = freeze_check_scopes(workflow, workspace, self.dir)
        if isolation is not None:
            policy = isolation.to_dict() if hasattr(isolation, "to_dict") else {"value": str(isolation)}
            if policy.get("network") == "none":
                policy["network_backend"] = "appcontainer"
            self.log.append("isolation_policy", policy=policy,
                            execution="local" if isinstance(isolation, LocalDevelopment) else "restricted")
        if workspace is not None:
            self.log.append("workspace_created", root=str(getattr(workspace, "root", workspace)))
        self.memory_mb = memory_mb
        self.memory_job = memory_job
        self.disk_limit_mb = disk_limit_mb
        self.shared_workspace = bool(workflow.limits.get("shared_workspace",
                                    workspace is not None and workspace.private_workers_root is not None))
        log_resource_limits(self.log, list(self.secret_values), self.memory_mb, self.memory_job, self.disk_limit_mb)

        self.max_depth = int(workflow.limits.get("max_depth", 3))
        raw_worker_limit = int(workflow.limits.get("max_workers", 16))
        # 0 = 不限制；worker 数由预算/墙钟兜底，而不是人为设一个很小的总数。
        self.max_workers = raw_worker_limit if raw_worker_limit > 0 else 1_000_000_000
        self.max_total_workers = int(workflow.limits.get("max_total_workers", 0)) or 1_000_000_000
        self._board = TaskBoard()
        self._waiting_claims: dict[str, str] = {}
        self._spawn_keys: dict[str, str] = {}
        self._dispatched_parents: set[str] = set()
        self.worker_limiter = worker_limiter
        # 整次运行的总闸：per-worker 预算管单个节点，这里管整棵树
        self.max_wall_seconds = min(
            float(workflow.limits.get("max_wall_seconds", 604800)),
            float(workflow.limits.get("max_total_seconds", 604800)),
        )
        self.soft_wall_seconds = min(
            float(workflow.limits.get("soft_wall_seconds", self.max_wall_seconds)),
            self.max_wall_seconds,
        )
        self.max_total_tokens = max(0, int(workflow.limits.get("max_total_tokens", 0)))
        self.max_total_hard_tokens = int(workflow.limits.get("max_total_hard_tokens", 0))
        self.max_total_cost_usd = workflow.limits.get("max_total_cost_usd")
        self.total_tokens = 0
        self.total_cost_usd = 0.0
        self._budget_tripped = False
        self._connection_gates: dict[str, Any] = {}
        self._total_budget_logged = False
        self._hard_stopped = False
        self._init_pause()
        self._hard_workers: set[str] = set()
        self.hard_stop_count = 0
        self.contract_violation_count = 0
        self.run_deadline: float | None = None
        self.scheduler = Scheduler(
            max_concurrent or int(workflow.limits.get("max_concurrent", 2)), worker_limiter
        )
        self._scheduled_owner = threading.local()

        # plan / 笔记：落在磁盘上，重启或续跑时读回来；不靠对话记忆
        self.state_path = self.dir / "state.json"
        self.state: dict[str, Any] = self._load_state()
        self.workers: dict[str, WorkerInstance] = {}
        self._lock = threading.RLock()
        self._futures: dict[str, Any] = {}          # worker_id -> Future（异步分支的 join 用）
        self._stop_events: dict[str, Any] = {}      # worker_id -> threading.Event（协作式取消）
        self._executions: dict[str, Any] = {}
        self._followups: dict[str, Any] = {}
        self._run_active = False
        self._execution_reservation = None
        self._continuation_cancelled = threading.Event()
        self._round_limits: dict[str, int] = {}
        self._seq = 0
        self.started_at = time.time()
        self._elapsed_before = 0.0
        self._restored: list[str] = []
        self._interrupted: list[str] = []
        self._unstarted_workers: set[str] = set()
        self._recovering_children: tuple[WorkerInstance, ...] = ()
        self._first_turn_recovery = None
        self._restore_revision = None
        self._root_id: str | None = None
        self.root_ready = threading.Event()
        self._beats: dict[str, float] = {}          # worker_id -> 最后一次心跳时间
        self._stuck_reported: set[str] = set()
        self._suspect_workers: set[str] = set()
        if restore:
            self._restore()
    def _run_hooks(self, worker: WorkerInstance, when: str) -> None:
        if not self.hooks_enabled:
            return
        super()._run_hooks(worker, when)
    def _deadline_exceeded(self) -> bool:
        return self.run_deadline is not None and time.time() > self.run_deadline
    @staticmethod
    def _charge_worker_wall(worker: WorkerInstance) -> None:
        now = time.time()
        if worker.wall_charge_at is not None:
            worker.budget.charge(seconds=now - worker.wall_charge_at)
        worker.wall_charge_at = now

    def _wait_time_remaining(self, worker: WorkerInstance, wait_deadline: float) -> tuple[float, str]:
        stop_event = self._stop_events.get(worker.id)
        if stop_event is not None and stop_event.is_set():
            return 0.0, "调用 worker 已收到停止请求"
        now = time.time()
        limits = [(wait_deadline - time.monotonic(), "本次等待时长已到")]
        if self.run_deadline is not None:
            limits.append((self.run_deadline - now, "整次运行的剩余时间已用完"))
        if worker.budget.wall_seconds > 0:
            uncharged = 0.0 if worker.wall_charge_at is None else max(0.0, now - worker.wall_charge_at)
            remaining = worker.budget.wall_seconds - worker.budget.spent_seconds - uncharged
            limits.append((remaining, "调用 worker 的剩余时间已用完"))
        return min(limits, key=lambda limit: limit[0])

    def _charge_total(self, tokens: int, cost_usd: float | None = None) -> None:
        with self._lock:
            if tokens > 0:
                self.total_tokens += tokens
                if (self.max_total_hard_tokens and not self._hard_stopped
                        and self.total_tokens >= self.max_total_hard_tokens):
                    self._hard_stopped = True
                    self.hard_stop_count += 1
                    self.log.append("budget_hard_stop", scope="run",
                                    spent=self.total_tokens,
                                    limit=self.max_total_hard_tokens)
                    for worker_id in list(self.workers):
                        self.force_stop(worker_id)
            if cost_usd:
                self.total_cost_usd += cost_usd
            self._budget_tripped = self._budget_tripped or self._soft_budget_exhausted()

    def _soft_budget_exhausted(self) -> bool:
        return (self.max_total_tokens > 0 and self.total_tokens >= self.max_total_tokens or
                self.max_total_cost_usd is not None and self.total_cost_usd >= float(self.max_total_cost_usd))

    def _hard_worker_limit(self, tpl) -> int:
        env = os.environ.get("FORCHAT_HARD_TOKENS")
        try:
            env_limit = int(env) if env else 0
        except ValueError:
            env_limit = 0
        return env_limit or int(getattr(tpl.budget, "hard_tokens", 0) or 0)
    def _hard_stop_worker(self, worker: WorkerInstance, scope: str, limit: int) -> None:
        if worker.id in self._hard_workers:
            return
        self._hard_workers.add(worker.id)
        self.hard_stop_count += 1
        self.log.append("budget_hard_stop", worker_id=worker.id, scope=scope,
                        spent=worker.budget.spent_tokens, limit=limit)
        self.force_stop(worker.id)

    # ------------------------------------------------------------------ 宿主侧干预
    def _mailbox(self, worker_id: str) -> Mailbox:
        with self._lock:
            return self._mailboxes.setdefault(worker_id, Mailbox())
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
    ) -> WorkerInstance | None:
        from ..primitives.runtime_launch import prepare_worker_launch

        with self._lock:
            if parent is not None and self._continuation_cancelled.is_set():
                self.log.append("spawn_rejected", reason="stopped", template=template, worker_id=parent.id)
                return None
            try:
                text(task, "task")
            except ContractError as exc:
                self.log.append("spawn_rejected", reason="invalid_task", error=str(exc), template=template)
                return None
            if template not in self.wf.workers:
                self.log.append("spawn_rejected", reason="unknown_template", template=template,
                                parent=parent.id if parent else None)
                return None
            tpl = self.wf.workers[template]
            if tpl.check_scope_source is not None:
                fixed = self._fixed_check_scopes.get(template, {})
                if "scope" not in fixed:
                    self.log.append("spawn_rejected", reason="invalid_check_scope", template=template,
                                    detail=fixed.get("problem", "缺少运行启动时冻结的工作流验收声明"))
                    return None
                if tpl.require_checks:
                    check_scope = fixed["scope"]
                dispatch_preflight = fixed_dispatch_preflight(tpl, parent, fixed, dispatch_preflight)
            if tpl.require_check_receipt and not (dispatch_preflight or {}).get("check_receipt"):
                self.log.append("spawn_rejected", reason="check_receipt_required", template=template,
                                worker_id=parent.id if parent else None)
                return None
            if self._allocation_blocker(template, parent, depth):
                return None

            chosen_scope = effective_scope(scope, tpl.scope, parent.scope if parent else [])
            if parent is not None and (problem := scope_grant_problem(
                worker_root(parent, self.workspace), chosen_scope, parent.scope,
            )):
                self.log.append("spawn_rejected", worker_id=parent.id, reason="scope_grant",
                                template=template, requested=chosen_scope, detail=problem)
                return None
            self._seq += 1
            worker_id = f"n{self._seq:03d}-{template}"
            if self.worker_models:
                selected = self.worker_models.select(template, (dispatch_preflight or {}).get("model_choice"))
                dispatch_preflight = {**(dispatch_preflight or {}), "model_choice": selected.key}
            if parent:
                dispatch_preflight = bind_review(parent, self.wf.workers[parent.template], tpl, worker_id, dispatch_preflight)
            worker = WorkerInstance(
                id=worker_id,
                template=template,
                task=task,
                parent_id=parent.id if parent else None,
                depth=depth,
                budget=Budget(**{k: getattr(tpl.budget, k) for k in
                                 ("tokens", "wall_seconds", "max_cost_usd")}),
                scope=chosen_scope, check_scope=check_scope, dispatch_preflight=dispatch_preflight,
                inherited_messages=inherited_messages or [], facts_owner=facts_owner, worktree_ref=worktree_ref,
            )
            launch = prepare_worker_launch(self.dir, worker)
            if parent_plan and parent and not (parent.dispatch_preflight or {}).get("acceptance_cases"):
                parent.dispatch_preflight = {**(parent.dispatch_preflight or {}), **parent_plan}
            else:
                parent_plan = None
            self.workers[worker_id] = worker
            self._beats[worker_id] = time.time()
        change(self, "worker_created", worker_id=worker_id, template=template, depth=depth,
                        parent=parent.id if parent else None, task=task, scope=chosen_scope,
                        **({"requirement_root": True} if not parent and tpl.dispatch_acceptance == "requirement" else {}),
                        dedupe_key=dedupe_key, **({"check_scope": check_scope} if check_scope else {}),
                        **delivery_output_fields(worker), **launch,
                        **({"parent_plan": parent_plan} if parent_plan else {}),
                        **({"dispatch_sha256": dispatch_sha256} if dispatch_sha256 is not None else {}),
                        **({"dispatch_preflight": dispatch_preflight} if dispatch_preflight else {}))
        return worker

    # ------------------------------------------------------------------ 心跳
    def _beat(self, worker_id: str) -> None:
        with self._lock:
            self._beats[worker_id] = time.time()

    def stuck_workers(self, threshold_seconds: float = 300.0) -> list[dict[str, Any]]:
        """超过 threshold 没有心跳的 running/queued worker——服务端和前端用它发现卡死。"""
        now = time.time()
        with self._lock:
            result: list[dict[str, Any]] = []
            for wid, item in self.workers.items():
                if item.status not in ("running", "queued"):
                    continue
                beat = self._beats.get(wid)
                idle = None if beat is None else round(now - beat, 1)
                if idle is None or idle >= threshold_seconds:
                    result.append({"worker_id": wid, "status": item.status,
                                   "idle_seconds": idle})
            return result

    def _start_watchdog(self) -> threading.Event:
        from ..primitives.runtime_monitor import start_watchdog

        return start_watchdog(self)

    # ------------------------------------------------------------------ 资源感知
    def _allocation_blocker(self, template, parent, depth):
        """Check under the runtime lock before allocation and again when reserving a worker."""
        if self._deadline_exceeded():
            reason, fields = "wall_clock", {"limit": self.max_wall_seconds}
        elif depth > self.max_depth:
            reason, fields = "max_depth", {"depth": depth}
        elif len(self.workers) >= self.max_total_workers:
            reason, fields = "max_total_workers", {"limit": self.max_total_workers}
        elif (active := self._active_worker_count()) >= self.max_workers:
            reason, fields = "max_workers", {"limit": self.max_workers, "active": active}
        elif self._budget_tripped:
            reason, fields = "total_budget", {"total_tokens": self.total_tokens, "limit": self.max_total_tokens}
        else:
            return ""
        self.log.append("spawn_rejected", reason=reason, template=template, parent=parent.id if parent else None, **fields)
        return reason

    def _active_worker_count(self, exclude=None) -> int:
        return sum(1 for item in self.workers.values() if item.id != exclude and (
            item.status in ("pending", "queued", "running") or item.id in self._followups
        ))

    def resources(self) -> dict[str, Any]:
        """当前运行还剩多少资源。派 worker 前后都该看一眼，而不是把它跑死再发现。"""
        with self._lock:
            remaining = max(0, self.max_total_tokens - self.total_tokens) if self.max_total_tokens else None
            return {
                "tokens": {
                    "used": self.total_tokens,
                    "limit": self.max_total_tokens,
                    "remaining": remaining,
                },
                "cost_usd": {
                    "used": round(self.total_cost_usd, 6),
                    "limit": self.max_total_cost_usd,
                },
                "wall_seconds": {"limit": self.max_wall_seconds, "deadline": self.run_deadline},
                "workers": {"active": self._active_worker_count(), "limit": self.max_workers,
                            "created": len(self.workers), "total_limit": self.max_total_workers},
                "queue": {
                    "waiting": self.scheduler.stats()["pending"],
                    "concurrency": self.scheduler.max_concurrent,
                },
                "concurrency": self.scheduler.stats(),
            }
    def release_secrets(self) -> None:
        for lease in self.secret_leases.values():
            self.secret_broker.revoke(lease.handle)
        self.secret_leases.clear()
        self.secret_values.clear()
