"""Aggregate resource observability across recent runs."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from .primitives import EventLog
from .run_audit import resource_totals


def _run_row(run_dir: Path) -> dict[str, Any] | None:
    try:
        totals = resource_totals(EventLog.iter_existing(run_dir, require_complete=True))
    except OSError:
        return None
    if totals["limits"] is None and not totals["disk_samples"]:
        return None
    return {"id": run_dir.name, **totals}


def report(manager: Any, limit: int = 50) -> dict[str, Any]:
    root = Path(manager.runs_root)
    rows: list[dict[str, Any]] = []
    if root.is_dir():
        dirs = sorted((path for path in root.iterdir() if path.is_dir()),
                      key=lambda path: path.stat().st_mtime, reverse=True)
        for run_dir in dirs[:max(1, limit)]:
            row = _run_row(run_dir)
            if row is not None:
                rows.append(row)
    try:
        free_mb = shutil.disk_usage(root if root.exists() else Path.cwd()).free // (1024 * 1024)
    except OSError:
        free_mb = 0
    limiter = getattr(manager, "worker_limiter", None)
    return {
        "runs": rows,
        "totals": {
            "runs_with_limits": len(rows),
            "disk_exceeded": sum(row["disk_exceeded"] for row in rows),
            "disk_peak_mb": max((row["disk_peak_mb"] for row in rows), default=0),
        },
        "global": {
            "free_disk_mb": free_mb,
            "min_free_disk_mb": getattr(manager, "min_free_disk_mb", 0),
            "run_memory_mb": getattr(manager, "run_memory_mb", 0),
            "run_cpu_seconds": getattr(manager, "run_cpu_seconds", 0),
            "run_disk_mb": getattr(manager, "run_disk_mb", 0),
            "worker_limit": getattr(limiter, "max_workers", None),
            "workers_active": getattr(limiter, "active", None),
        },
    }
