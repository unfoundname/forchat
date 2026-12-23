"""Workflow require_hygiene report gate."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import MINIMAL, run, tmpdir

from forchat import subproc
from forchat.isolation import workspace_scope
from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.tools.repo_hygiene import repo_hygiene


def _git(cwd: Path, *args: str) -> None:
    proc = subproc.run(["git", *args], cwd=cwd, timeout=30)
    if proc.returncode != 0:
        raise AssertionError(proc.stderr or proc.stdout)


def test_require_hygiene_blocks_report() -> None:
    root = tmpdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "test")
    (root / "tracked.txt").write_text("ok\n", encoding="utf-8")
    _git(root, "add", "tracked.txt")
    _git(root, "commit", "-q", "-m", "init")

    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["tools"] = ["report", "repo_hygiene"]
    raw["workers"]["root"]["require_hygiene"] = True
    raw["workers"]["root"]["can_spawn"] = []
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent, known_tools={"repo_hygiene"})
    turns = [
        tool_chunks([("report", {"verdict": "PASS", "summary": "too early"})]),
        tool_chunks([("repo_hygiene", {})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "done"})]),
    ]
    provider = FakeProvider(lambda messages: turns.pop(0))
    external = {
        "repo_hygiene": (
            {"type": "function", "function": {"name": "repo_hygiene"}},
            lambda raw_args: repo_hygiene(),
        )
    }
    with workspace_scope(root):
        runtime = Runtime(workflow, provider, tmpdir(), external_tools=external)
        worker = runtime.start("hygiene gate")
    assert worker.status == "done", worker.status
    assert any(event.get("reason") == "hygiene" for event in runtime.log.query(type="report_rejected"))


def main() -> int:
    return run("Workflow hygiene gate 自检", [
        ("未跑 hygiene 拒绝 report", test_require_hygiene_blocks_report),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
