"""RunManager：run 目录之上的服务层（列表/状态/运行图/附件/停止/替换/限流/metrics 缓存）。"""
from __future__ import annotations

import json
import os
import threading
import time
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable

from .primitives import EventLog, Replay
from .primitives.run_delivery import current_run_report
from .primitives.worker_events import (
    RunCompletion,
    observe_stopped_workers,
    project_worker_events,
    worker_tool_snapshot,
    worker_waiting_for_start,
)
from .run_audit import summary as audit_summary
from .run_definition import prewarm_definition
from .run_history import root_delivery_outcome, summary_signature
from .run_queue import RunQueueMixin
from .run_runtime import RunAssemblyMixin
from .run_services import make_runtime_services
from .run_workspace import RunWorkspaceIndex
from .runs import (
    ACTIVE_EXECUTOR_STATUSES,
    detached_executor_status,
    is_run_directory,
    observed_executor_status,
    run_directories,
)
from .warm_pool import WarmThreadPool
from .workflow_lab import WorkflowLab
from .workflow_registry import WorkflowRegistry
from .workflows import Runtime, WorkflowDef

DEFAULT_POOL = WarmThreadPool(warm=2, max_workers=int(os.environ.get("FORCHAT_RUN_POOL_WORKERS", "100")))
_ReportPhase = tuple[RunCompletion | None, dict | None, dict]
class RunManager(RunAssemblyMixin, RunQueueMixin):
    def __init__(
        self,
        runs_root: Path,
        workflows_root: Path,
        provider_factory: Callable[[], Any],
        external_tools_factory: Callable[[], dict] | None = None,
        skill_loader: Callable[[str], str | None] | None = None,
        guard: Callable[[str, str, list[str]], str | None] | None = None,
        token: str | None = None,
        rate_limit_per_min: int = 120,
        pricing: Any | None = None,
        keep_runtimes: int = 100,
        metrics_ttl: float = 5.0,
        thread_pool: WarmThreadPool | None = None,
        extra_workflow_roots: list[Path] | None = None,
        max_active_runs: int = int(os.environ.get("FORCHAT_MAX_ACTIVE_RUNS", "100")),
        max_runs_per_workflow: int = int(os.environ.get("FORCHAT_MAX_RUNS_PER_WORKFLOW", "100")),
        isolation: Any | None = None,
        project_root: Path | None = None,
        use_worktrees: bool = False,
        workflow_registry: WorkflowRegistry | None = None,
        project_stream_factory: Callable[[str], Callable[..., Any]] | None = None,
    ) -> None:
        self.runs_root = Path(runs_root)
        self.workflows_root = Path(workflows_root)
        self.extra_workflow_roots = [Path(item) for item in (extra_workflow_roots or [])]
        self.workflow_registry = workflow_registry
        self.provider_factory = provider_factory
        self.project_stream_factory = project_stream_factory
        self._stream_provider_factory = provider_factory
        self.external_tools_factory = external_tools_factory
        self.skill_loader = skill_loader
        self.guard = guard
        self.token = token
        self.rate_limit_per_min = rate_limit_per_min
        self.pricing = pricing
        self.keep_runtimes = max(1, keep_runtimes)
        self.metrics_ttl = max(0.0, float(metrics_ttl))
        self._metrics_cache: tuple[float, str] | None = None
        self._summary_cache: dict[str, tuple[tuple[int, int], str | None, dict[str, Any], _ReportPhase]] = {}
        self._workspace_index = RunWorkspaceIndex()
        self._pool = thread_pool or DEFAULT_POOL
        self.workflow_lab = WorkflowLab(self)
        self._running: set[str] = set()
        self._resuming: set[str] = set()
        self._runtimes: dict[str, Runtime] = {}
        self._rate: dict[str, tuple[float, int]] = {}
        self._lock = threading.Lock()
        self._definition_cache: dict[str, tuple[int, int, WorkflowDef]] = {}
        self.isolation = isolation
        self.secret_broker, self.worker_limiter, self.min_free_disk_mb, self.run_memory_mb, self.run_cpu_seconds, self.run_disk_mb = make_runtime_services()
        self.project_root = Path(project_root or Path.cwd())
        self.use_worktrees = use_worktrees or os.environ.get("FORCHAT_WORKTREES") == "1"
        self._init_run_queue(max_active_runs, max_runs_per_workflow)
        prewarm_definition(self._definition_cache, self.workflows_root, "minimal")
    def stop(self, run_id: str) -> int | None:
        """请求停止某个运行里的所有 worker；运行不存在返回 None，已结束返回 0。"""
        with self._lock:
            cancelled = self._cancel_queued_locked(run_id)
            runtime = self._runtimes.get(run_id) if cancelled is None else None
        if cancelled is not None:
            try:
                if cancelled.on_finished is not None:
                    cancelled.on_finished(cancelled.runtime.dir)
            finally:
                self._dispatch_runs()
            return 1
        if runtime is not None:
            return runtime.stop_all()
        return 0 if (self.runs_root / run_id).is_dir() else None
    def stop_worker(self, run_id: str, worker_id: str, *, expected_delivery=None) -> bool | None:
        runtime = self._runtimes.get(run_id)
        if runtime is None:
            return None
        return runtime.force_stop(worker_id, expected_delivery=expected_delivery)
    def steer(self, run_id: str, text: str, *, worker_id=None, expected_delivery=None, request_id=None) -> str | None:
        runtime = self._runtimes.get(run_id)
        if runtime is None:
            return None
        # The run is visible just before its root's creation is journaled.
        # Wait for that event only on an admitted run, never on an idle queue.
        if not worker_id and not runtime._root_id:
            with self._lock:
                admitted = run_id in self._scheduler.active
            if admitted:
                runtime.root_ready.wait(timeout=2)
        target = worker_id or runtime._root_id
        if not target or not runtime.steer(target, text, expected_delivery=expected_delivery, request_id=request_id):
            return ""
        return target
    def replace_worker(self, run_id: str, worker_id: str, task: str | None, *, expected_delivery=None) -> str | None:
        runtime = self._runtimes.get(run_id)
        if runtime is None:
            return None
        child = runtime.replace_worker(worker_id, task, expected_delivery=expected_delivery)
        return child.id if child is not None else ""
    def allow(self, client_ip: str) -> bool:
        """极简限流：每 IP 每分钟 N 次（0 = 关闭）。"""
        if self.rate_limit_per_min <= 0:
            return True
        now = time.time()
        with self._lock:
            start, count = self._rate.get(client_ip, (now, 0))
            if now - start >= 60:
                start, count = now, 0
            count += 1
            self._rate[client_ip] = (start, count)
            return count <= self.rate_limit_per_min
    # ------------------------------------------------------------------ 读
    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        return [self._summary(path) for path in self._iter_runs(limit)]
    def artifacts(self, run_id: str) -> list[dict[str, Any]] | None:
        run_dir = self.runs_root / run_id
        if not run_dir.is_dir():
            return None
        folder = run_dir / "artifacts"
        if not folder.is_dir():
            return []
        items = []
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                try:
                    stat = path.stat()
                except OSError:
                    continue
                items.append({
                    "name": str(path.relative_to(folder)).replace("\\", "/"),
                    "size": stat.st_size,
                    "mtime": stat.st_mtime,
                })
        return items
    def artifact_path(self, run_id: str, name: str) -> Path | None:
        runs_root = self.runs_root.resolve()
        run_dir = (runs_root / run_id).resolve()
        if run_dir.parent != runs_root:
            return None
        folder = (run_dir / "artifacts").resolve()
        if not folder.is_dir() or folder.parent != run_dir:
            return None
        target = (folder / name).resolve()
        if not target.is_relative_to(folder) or not target.is_file():
            return None
        return target
    def live(self, run_id: str) -> dict[str, Any] | None:
        """活跃 run 的实时快照；CLI/已结束 run 从事件+worker 快照重建。"""
        with self._lock:
            runtime = self._runtimes.get(run_id)
        if runtime is not None:
            return runtime.live_snapshot()
        run_dir = self._run_directory(run_id)
        return self._file_snapshot(run_dir) if run_dir is not None else None
    def _file_snapshot(self, run_dir: Path) -> dict[str, Any]:
        executor = self._executor_status(run_dir)
        events = list(EventLog.iter_existing(run_dir))
        view = observe_stopped_workers(project_worker_events(events), executor)
        graph = Replay.graph_view(view)
        executor = observed_executor_status(executor, view.finished is not None)
        last_event: dict[str, dict[str, Any]] = {}
        outputs: dict[str, str] = {}
        contexts: dict[str, dict[str, Any]] = {}
        usages: dict[str, dict[str, Any]] = {}
        rounds: dict[str, int] = {}
        current_workers: set[str] = set()
        for event in events:
            wid = event.get("worker_id")
            row = view.workers.get(wid)
            if row is None or event.get("delivery", row["delivery"]) != row["delivery"]:
                continue
            if row["start"] is None or event is row["start"]:
                current_workers.add(wid)
            if wid not in current_workers or worker_waiting_for_start(row) and event is not row["start"]:
                continue
            last_event[wid] = event
            kind, number = event.get("type"), event.get("round")
            if kind == "worker_restarted":
                rounds.pop(wid, None)
            elif type(number) is int and number > 0:
                rounds[wid] = max(rounds.get(wid, 0), number)
            if kind == "assistant_message":
                outputs[wid] = str(event.get("text") or "")
            elif kind == "worker_usage":
                usages[wid] = event
            elif kind == "worker_context":
                contexts[wid] = {
                    "messages": int(event.get("messages") or 0),
                    "chars": int(event.get("chars") or 0),
                    "tokens_est": int(event.get("chars") or 0) // 4,
                    "images": int(event.get("images") or 0),
                }

        now = time.time()
        workers: list[dict[str, Any]] = []
        measured_completion = 0
        for node in graph.get("nodes", []):
            wid = node["id"]
            row = view.workers[wid]
            tool = worker_tool_snapshot(row) if executor in ("running", "external") else None
            status = node.get("status")
            if executor == "interrupted" and status in ("pending", "queued", "running"):
                status = "interrupted"
            out = outputs.get(wid, "")
            last = last_event.get(wid) or {}
            created_at = (row["created"] or {}).get("ts")
            usage = usages.get(wid) or {}
            completion = int(
                usage.get("completion_tokens")
                or ((row["done"] or {}).get("budget") or {}).get("completion_tokens")
                or 0
            )
            generation = float(usage.get("generation_seconds") or 0)
            if generation <= 0 and completion:
                generation = max(1.0, float(last.get("ts") or now) - float(created_at or now))
            tps = round(completion / generation, 2) if generation > 0 and completion else 0.0
            if generation > 0:
                measured_completion += completion
            workers.append({
                "id": wid,
                "template": node.get("template"),
                "parent_id": node.get("parent"),
                "depth": node.get("depth", 0),
                "status": status,
                "task": node.get("task", ""),
                "created_at": created_at,
                "round": rounds.get(wid, 0),
                "idle_seconds": round(now - float(last.get("ts") or now), 1),
                "context": contexts.get(wid),
                "current_tool": tool,
                "waiting_tool": tool is not None,
                "tps": tps,
                "generation_seconds": round(generation, 2),
                "output": out[-4000:],
                "last_event": {"type": last.get("type"), "tool": last.get("tool"),
                               "ts": last.get("ts")},
                "budget": row["budget"],
                "report": row["report"] if row["report_order"] >= view.phase_start else None,
            })
        total = sum(
            ((item.get("budget") or {}).get("tokens") or [0])[0]
            if isinstance((item.get("budget") or {}).get("tokens"), list)
            else 0
            for item in workers
        )
        total_generation = sum(
            float(item.get("generation_seconds") or 0) for item in workers
        )
        total_tps = round(measured_completion / total_generation, 2) if total_generation else 0.0
        return {
            "run": {"now": now, "total_tokens": total, "total_tps": total_tps,
                    "elapsed_seconds": None, "max_concurrent": None, "scheduler": {},
                    "executor_status": executor},
            "workers": workers,
        }
    def status(self, run_id: str, *, include_report: bool = False) -> dict[str, Any] | None:
        run_dir = self._run_directory(run_id)
        return self._summary(run_dir, include_report=include_report) if run_dir is not None else None

    def _run_directory(self, run_id: str) -> Path | None:
        path = self.runs_root / run_id
        if path.name != run_id or path.parent != self.runs_root:
            return None
        return path if is_run_directory(path, registered=self._queued_state(run_id) is not None) else None

    def graph(self, run_id: str, *, timeline: bool = False, revision: str | None = None) -> dict[str, Any] | None:
        """运行图：节点 + 父子边，前端画网状结构用。"""
        run_dir = self._run_directory(run_id)
        if run_dir is None:
            return None
        return self._workspace_index.graph(run_dir, self._executor_status(run_dir), timeline, revision)

    def reports(self, run_id: str, identity: str | None = None):
        run_dir = self._run_directory(run_id)
        return self._workspace_index.reports(run_dir, identity) if run_dir is not None else None

    def run_capacity(self, run_id: str):
        with self._lock:
            runtime = self._runtimes.get(run_id)
        if runtime is None or runtime.paused:
            return None
        return runtime.scheduler.stats(capacity=True)

    def scheduled_run_status(self, run_id: str) -> str | None:
        status = self._queued_state(run_id)
        if status == "running":
            with self._lock:
                runtime = self._runtimes.get(run_id)
            if runtime is not None and runtime.paused:
                return "paused"
        return status

    def _executor_status(self, run_dir: Path) -> str:
        return self.scheduled_run_status(run_dir.name) or detached_executor_status(run_dir)

    def run_observation(self, run_dir: Path, status: str, finished: bool, *, executor: str | None = None) -> dict[str, Any]:
        observed = observed_executor_status(executor or self._executor_status(run_dir), finished)
        return {"status": status if observed == "finished" else observed,
                "alive": observed in ACTIVE_EXECUTOR_STATUSES,
                "finished": observed == "finished", "executor_status": observed}
    def plans(self, run_id: str) -> list[dict[str, Any]] | None:
        """每个 worker 当前 plan（前端/巡检用）。"""
        run_dir = self.runs_root / run_id
        folder = run_dir / "plans"
        if not run_dir.is_dir():
            return None
        items: list[dict[str, Any]] = []
        if folder.is_dir():
            for path in sorted(folder.glob("*.json")):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if isinstance(data, dict):
                    items.append(data)
        return items
    def plan(self, run_id: str, worker_id: str) -> dict[str, Any] | None:
        """单个 worker 的当前 plan + revision 历史。"""
        if "/" in worker_id or "\\" in worker_id or ".." in worker_id:
            return None
        run_dir = self.runs_root / run_id
        path = run_dir / "plans" / f"{worker_id}.json"
        if not path.is_file():
            return None
        try:
            plan = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        history: list[dict[str, Any]] = []
        history_path = run_dir / "plans" / f"{worker_id}.history.jsonl"
        if history_path.is_file():
            for line in history_path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict):
                    history.append(item)
        return {"plan": plan, "history": history[-50:]}
    def metrics_text(self) -> str:
        """Prometheus 文本格式。带 TTL 缓存：scrape 不能每次重读全部事件。"""
        now = time.time()
        if self._metrics_cache is not None and now - self._metrics_cache[0] < self.metrics_ttl:
            return self._metrics_cache[1]

        runs = self.list_runs(1000)
        running = sum(1 for item in runs if item["status"] == "running")
        workers = sum(int(item["workers"] or 0) for item in runs)
        tokens = sum(int(item["tokens"] or 0) for item in runs)
        cost = sum(float(item["cost_usd"] or 0) for item in runs)
        hard_stops = sum(int(item.get("hard_stops") or 0) for item in runs)
        violations = sum(int(item.get("contract_violations") or 0) for item in runs)
        stuck = sum(len(rt.stuck_workers()) for rt in list(self._runtimes.values()))
        status_counts: dict[str, int] = {}
        for item in runs:
            status_counts[str(item["status"])] = status_counts.get(str(item["status"]), 0) + 1
        status_lines = "".join(
            f'forchat_runs_by_status{{status="{status}"}} {count}\n'
            for status, count in sorted(status_counts.items())
        )
        text = (
            "# HELP forchat_runs_total Total runs known to this server.\n"
            "# TYPE forchat_runs_total gauge\n"
            f"forchat_runs_total {len(runs)}\n"
            "# HELP forchat_runs_running Runs that have not finished yet.\n"
            "# TYPE forchat_runs_running gauge\n"
            f"forchat_runs_running {running}\n"
            "# HELP forchat_workers_total Workers across known runs.\n"
            "# TYPE forchat_workers_total gauge\n"
            f"forchat_workers_total {workers}\n"
            "# HELP forchat_tokens_total Tokens across known runs.\n"
            "# TYPE forchat_tokens_total gauge\n"
            f"forchat_tokens_total {tokens}\n"
            "# HELP forchat_cost_usd_total Estimated cost across known runs.\n"
            "# TYPE forchat_cost_usd_total gauge\n"
            f"forchat_cost_usd_total {cost:.6f}\n"
            "# HELP forchat_budget_hard_stops_total Hard budget stops across known runs.\n"
            "# TYPE forchat_budget_hard_stops_total gauge\n"
            f"forchat_budget_hard_stops_total {hard_stops}\n"
            "# HELP forchat_contract_violations_total Contract hash/check violations.\n"
            "# TYPE forchat_contract_violations_total gauge\n"
            f"forchat_contract_violations_total {violations}\n"
            "# HELP forchat_stuck_workers Live workers without a recent heartbeat.\n"
            "# TYPE forchat_stuck_workers gauge\n"
            f"forchat_stuck_workers {stuck}\n"
            "# HELP forchat_runs_by_status Runs grouped by final status.\n"
            "# TYPE forchat_runs_by_status gauge\n"
            f"{status_lines}"
        )
        self._metrics_cache = (now, text)
        return text
    def _iter_runs(self, limit: int | None):
        with self._lock:
            queued = {ticket.id for ticket in self._scheduler.queued}
            active = set(self._scheduler.active)
            cancelled = set(self._cancelled)
        return run_directories(self.runs_root, queued | active | cancelled)[:limit]
    def _summary(self, run_dir: Path, *, include_report: bool = False) -> dict[str, Any]:
        queued_state = self._queued_state(run_dir.name)
        if queued_state in ("queued", "paused", "cancelled"):
            return {
                "id": run_dir.name,
                "status": queued_state,
                "workers": None,
                "tokens": None,
                "cost_usd": None,
                "hard_stops": 0,
                "contract_violations": 0,
                "elapsed": None,
                "alive": queued_state in ("queued", "paused"),
                "finished": False,
                "executor_status": queued_state,
                "stuck": [],
                "last_report": None,
            }
        executor = self._executor_status(run_dir)
        # The launcher owns the run until cleanup and report writing finish.
        active = run_dir.name in self._running
        signature = summary_signature(run_dir)
        cached = self._summary_cache.get(run_dir.name)
        if not active and cached is not None and cached[0] == signature:
            _, terminal, summary, phase = cached
        else:
            terminal, summary, phase = self._journal_summary(run_dir)
        observation = self.run_observation(run_dir, terminal or "done", terminal is not None, executor=executor)
        if observation["executor_status"] != summary.get("executor_status"):
            summary = {**summary, **observation}
        if not active:
            self._summary_cache[run_dir.name] = (signature, terminal, summary, phase)
        if include_report and observation["finished"]:
            completion, finished, root_report = phase
            report = current_run_report(run_dir, completion, finished=finished, summary=str(root_report.get("summary") or ""))
            if report:
                return {**summary, "finalReport": {"sha256": sha256(report.content).hexdigest(), "verdict": root_report.get("verdict")}}
        return summary

    def _journal_summary(self, run_dir: Path) -> tuple[str | None, dict[str, Any], _ReportPhase]:
        events = list(EventLog.iter_existing(run_dir))
        view = project_worker_events(events)
        last = view.finished
        latest = view.latest_report()
        runtime = self._runtimes.get(run_dir.name)
        stuck = runtime.stuck_workers() if runtime is not None else []
        terminal = (last.get("status") or "done") if last is not None else None
        phase = view.completion, last, view.latest_report(root_only=True) or {}
        return terminal, {
            **root_delivery_outcome(view),
            "id": run_dir.name,
            "workers": (last or {}).get("workers"),
            "tokens": (last or {}).get("total_tokens"),
            "cost_usd": (last or {}).get("total_cost_usd"),
            "hard_stops": (last or {}).get("budget_hard_stops", 0),
            "contract_violations": (last or {}).get("contract_violations", 0),
            "elapsed": (last or {}).get("elapsed"),
            "stuck": stuck,
            "last_report": latest,
            "resources": audit_summary(events),
        }, phase
