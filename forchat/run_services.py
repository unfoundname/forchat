"""Runtime services shared by all runs in a manager."""
from __future__ import annotations

import os
from pathlib import Path

from .app_paths import app_runs_dir
from .primitives.secrets import SecretBroker
from .worker_limiter import WorkerLimiter


def make_runtime_services() -> tuple[SecretBroker, WorkerLimiter, int, int, int, int]:
    return SecretBroker(), WorkerLimiter(
        int(os.environ.get("FORCHAT_MAX_TOTAL_WORKERS", "100"))
    ), int(os.environ.get("FORCHAT_MIN_FREE_DISK_MB", "512")), int(
        os.environ.get("FORCHAT_RUN_MEMORY_MB", "0")
    ), int(os.environ.get("FORCHAT_RUN_CPU_SECONDS", "0")), int(
        os.environ.get("FORCHAT_RUN_DISK_MB", "0")
    )


def make_run_memory_job(limit_mb: int, cpu_seconds: int = 0):
    if limit_mb <= 0:
        return None
    from .memory_job import MemoryJobError, create_run_job

    try:
        return create_run_job(limit_mb, cpu_seconds)
    except MemoryJobError as exc:
        raise ValueError(f"run memory quota unavailable: {exc}") from exc


def default_manager(*, runs_root: Path | None = None, **queue_limits: int):
    from .policy import Policy
    from .pricing import Pricing
    from .provider_selection import model_binding
    from .server_manager import RunManager
    from .stream_exec import ProcessStreamFactory
    from .tool_bridge import build as build_tools
    from .tool_bridge import build_skill_loader
    from .workflow_registry import WorkflowRegistry

    root = Path.cwd()
    runs = app_runs_dir() if runs_root is None else Path(runs_root)
    pricing = Pricing.load()
    catalog = WorkflowRegistry(installed_root=runs.resolve().parent / "workflows")
    return RunManager(
        runs_root=runs,
        workflows_root=catalog.builtin_root,
        extra_workflow_roots=[catalog.installed_root],
        workflow_registry=catalog,
        provider_factory=model_binding,
        project_stream_factory=lambda model: ProcessStreamFactory(model, attempts=2),
        external_tools_factory=build_tools,
        skill_loader=build_skill_loader(),
        guard=Policy(root).check,
        pricing=pricing if pricing.known() else None,
        token=os.environ.get("FORCHAT_SERVER_TOKEN") or None,
        rate_limit_per_min=int(os.environ.get("FORCHAT_RATE_LIMIT", 120)),
        metrics_ttl=float(os.environ.get("FORCHAT_METRICS_TTL", 5)), **queue_limits,
    )
