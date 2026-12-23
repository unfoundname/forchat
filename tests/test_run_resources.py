"""Aggregate resource report."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat.primitives import EventLog
from forchat.run_resources_report import report


def test_resource_report() -> None:
    root = tmpdir()
    run_dir = root / "run-1"
    log = EventLog(run_dir)
    try:
        log.append("run_resource_limits", memory_mb=256, run_memory_mb=2048,
                   run_cpu_seconds=30, run_disk_mb=4096)
        log.append("run_disk_used", mb=128, limit_mb=4096)
        log.append("run_disk_used", mb=512, limit_mb=4096)
        log.append("run_disk_exceeded")
        log.append("run_disk_exceeded")
        log.append("run_finished", status="failed")
    finally:
        log.close()
    pending = root / "run-with-no-journal"
    pending.mkdir()
    manager = SimpleNamespace(
        runs_root=root, min_free_disk_mb=512, run_memory_mb=2048,
        run_cpu_seconds=30, run_disk_mb=4096,
        worker_limiter=SimpleNamespace(max_workers=100, active=2),
    )
    with patch.object(EventLog, "__init__", side_effect=AssertionError("report opened a writer")):
        result = report(manager)
    assert list(pending.iterdir()) == []
    assert result["totals"]["runs_with_limits"] == 1
    assert result["totals"]["disk_peak_mb"] == 512
    assert result["totals"]["disk_exceeded"] == 2
    assert result["runs"][0]["status"] == "failed"
    assert result["global"]["worker_limit"] == 100
    assert result["runs"][0]["limits"]["run_memory_mb"] == 2048


def main() -> int:
    return run("资源总览自检", [("aggregate report", test_resource_report)])


if __name__ == "__main__":
    raise SystemExit(main())
