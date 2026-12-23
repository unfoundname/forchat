"""Run-level resource audit records."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def record_limits(runtime: Any, *, memory_mb: int | None, run_memory_mb: int | None,
                   run_cpu_seconds: int | None, run_disk_mb: int | None,
                   worktrees: bool | None = None, seeded_worktrees: bool = False) -> None:
    log = getattr(runtime, "log", runtime)
    log.append(
        "run_resource_limits",
        memory_mb=memory_mb,
        run_memory_mb=run_memory_mb,
        run_cpu_seconds=run_cpu_seconds,
        run_disk_mb=run_disk_mb,
        worktrees=worktrees,
        seeded_worktrees=seeded_worktrees,
        **({"service_providers": runtime.providers.snapshot()} if getattr(runtime, "providers", None) else {}),
        **({"worker_models": runtime.worker_models.snapshot()} if getattr(runtime, "worker_models", None) else {}),
        **({"template_history": runtime.template_history} if getattr(runtime, "template_history", None) else {}),
        **({"claim_history": runtime.claim_history} if getattr(runtime, "claim_history", None) else {}),
    )


def resource_totals(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    limits = None
    status = "running"
    exceeded = 0
    samples = 0
    peak = 0
    for event in events:
        kind = event.get("type")
        if kind == "run_resource_limits":
            limits = event
        elif kind == "run_disk_exceeded":
            exceeded += 1
        elif kind == "run_disk_used":
            samples += 1
            peak = max(peak, int(event.get("mb") or 0))
        elif kind == "run_finished":
            status = event.get("status", "running")
    return {
        "limits": limits,
        "disk_exceeded": exceeded,
        "disk_peak_mb": peak,
        "disk_samples": samples,
        "status": status,
    }


def summary(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    totals = resource_totals(events)
    totals.pop("status")
    totals["disk_exceeded"] = bool(totals["disk_exceeded"])
    return totals
