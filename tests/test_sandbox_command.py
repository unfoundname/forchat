"""Packaged sidecar sandbox launcher selection."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat import exec as exec_mod


def test_frozen_appcontainer_command() -> None:
    had = hasattr(sys, "frozen")
    old = getattr(sys, "frozen", None)
    try:
        sys.frozen = True
        cmd, _ = exec_mod._wrap_sandbox(
            ["cmd.exe", "/c", "echo hi"],
            tmpdir(),
            {"FORCHAT_SANDBOX": "appcontainer",
             "FORCHAT_SANDBOX_WORKSPACE": str(tmpdir())},
        )
    finally:
        if had:
            sys.frozen = old
        else:
            delattr(sys, "frozen")
    assert "--sandbox-appcontainer" in cmd, cmd
    assert "--workspace" in cmd


def main() -> int:
    return run("打包 sidecar 沙箱入口自检", [
        ("frozen appcontainer 入口", test_frozen_appcontainer_command),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
