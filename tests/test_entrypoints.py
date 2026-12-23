"""Offline product entrypoints belong to the same checks run locally and in CI."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import ROOT, run


def _entrypoint(script: str) -> None:
    result = subprocess.run(
        [sys.executable, "-X", "utf8", script], cwd=ROOT,
        env=dict(os.environ, PYTHONIOENCODING="utf-8"), timeout=120,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_minimal_acceptance() -> None:
    _entrypoint("examples/workflows/minimal/acceptance.py")


def test_demo() -> None:
    _entrypoint("examples/run_demo.py")


def test_mcp_smoke() -> None:
    _entrypoint("examples/smoke_mcp.py")


if __name__ == "__main__":
    raise SystemExit(run("Offline entrypoints", [
        ("minimal acceptance", test_minimal_acceptance),
        ("demo", test_demo),
        ("MCP", test_mcp_smoke),
    ]))
