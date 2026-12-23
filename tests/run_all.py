"""Run the same complete offline checks as CI, with automatic test discovery.

    python tests/run_all.py

Architecture checks and local demo/MCP entrypoints are pytest tests too, so this
entrypoint cannot silently omit a new test file or a function missing from main().
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "pytest", "-q", *sys.argv[1:]], cwd=ROOT,
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        text=True, encoding="utf-8", errors="replace",
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
