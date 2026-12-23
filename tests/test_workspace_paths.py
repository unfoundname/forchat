"""Relative file tools must resolve inside the worker workspace."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

import forchat.tools  # noqa: F401 - register local tools
from forchat import registry
from forchat.isolation import workspace_scope


def test_write_edit_use_workspace() -> None:
    root = tmpdir()
    with workspace_scope(root):
        registry.execute("write_file", json.dumps({"path": "notes/a.txt", "content": "one\n"}))
        registry.execute("edit_file", json.dumps({
            "path": "notes/a.txt", "old_string": "one", "new_string": "two",
        }))
    assert (root / "notes" / "a.txt").read_text(encoding="utf-8") == "two\n"


def main() -> int:
    return run("工作区相对路径自检", [("write/edit", test_write_edit_use_workspace)])


if __name__ == "__main__":
    raise SystemExit(main())
