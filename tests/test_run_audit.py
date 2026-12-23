"""Run resource audit record."""
from __future__ import annotations

import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run

from forchat.primitives import EventLog
from forchat.run_audit import record_limits, summary


def test_resource_summary() -> None:
    with TemporaryDirectory(prefix="forchat-run-audit-") as folder:
        path = Path(folder)
        log = EventLog(path)
        try:
            record_limits(log, memory_mb=256, run_memory_mb=2048,
                          run_cpu_seconds=300, run_disk_mb=4096)
            log.append("run_disk_used", mb=128, limit_mb=4096)
            log.append("run_disk_used", mb=256, limit_mb=4096)
        finally:
            log.close()
        result = summary(EventLog.iter_existing(path))
    assert result["limits"]["run_memory_mb"] == 2048
    assert result["limits"]["run_cpu_seconds"] == 300
    assert result["disk_exceeded"] is False
    assert result["disk_peak_mb"] == 256
    assert result["disk_samples"] == 2


def main() -> int:
    return run("Run 资源审计自检", [("resource summary", test_resource_summary)])


if __name__ == "__main__":
    raise SystemExit(main())
