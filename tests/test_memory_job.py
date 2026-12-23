"""Windows run-level aggregate memory quota."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat import subproc
from forchat.isolation import job_scope
from forchat.memory_job import close, create_run_job


def test_run_memory_job_limits_child() -> None:
    if sys.platform != "win32":
        return
    job = create_run_job(128)
    work = tmpdir()
    script = work / "hog.py"
    script.write_text("data = bytearray(256 * 1024 * 1024)\nprint(len(data))\n", encoding="utf-8")
    try:
        with job_scope(job):
            proc = subproc.run([sys.executable, str(script)], cwd=work, timeout=30)
        assert proc.returncode != 0 or "MemoryError" in (proc.stderr or ""), (
            proc.returncode, (proc.stderr or "")[:200]
        )
    finally:
        close(job)


def test_run_job_with_cpu_limit() -> None:
    if sys.platform != "win32":
        return
    job = create_run_job(128, cpu_seconds=5)
    close(job)


def main() -> int:
    return run("Run 内存配额自检", [
        ("aggregate Job Memory", test_run_memory_job_limits_child),
        ("Job CPU time", test_run_job_with_cpu_limit),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
