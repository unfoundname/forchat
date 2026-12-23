"""Worker tool-step budget."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import MINIMAL, run, tmpdir

from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks


def test_worker_max_steps() -> None:
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["tools"] = ["read_state", "report"]
    raw["workers"]["root"]["max_steps"] = 2
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent)
    turns = [
        tool_chunks([("read_state", {})]),
        tool_chunks([("read_state", {})]),
        tool_chunks([("read_state", {})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "late"})]),
    ]
    runtime = Runtime(workflow, FakeProvider(lambda messages: turns.pop(0)), tmpdir())
    worker = runtime.start("step budget")
    events = runtime.log.query(type="worker_max_steps")
    assert events and events[-1]["limit"] == 2
    assert worker.status in ("stopped", "done", "killed"), worker.status


def main() -> int:
    return run("Worker 步数预算自检", [("max_steps", test_worker_max_steps)])


if __name__ == "__main__":
    raise SystemExit(main())
