"""Workflow repository-hygiene gate."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat import subproc
from forchat.isolation import workspace_scope
from forchat.tools.repo_hygiene import repo_hygiene


def _git(cwd: Path, *args: str) -> None:
    proc = subproc.run(["git", *args], cwd=cwd, timeout=30)
    if proc.returncode != 0:
        raise AssertionError(proc.stderr or proc.stdout)


def test_repo_hygiene_gate() -> None:
    root = tmpdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "test")
    (root / "tracked.txt").write_text("ok\n", encoding="utf-8")
    _git(root, "add", "tracked.txt")
    _git(root, "commit", "-q", "-m", "init")
    with workspace_scope(root):
        clean = repo_hygiene()
        assert clean.startswith("HYGIENE PASS"), clean
        (root / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
        dirty = repo_hygiene()
        assert "HYGIENE FAIL" in dirty
        assert "SENSITIVE" in dirty


def main() -> int:
    return run("仓库卫生自检", [
        ("hygiene gate", test_repo_hygiene_gate),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
