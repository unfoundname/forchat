"""Total worker fence regression."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import MINIMAL, run, tmpdir

from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks


def test_max_total_workers_fence() -> None:
    """max_total_workers 限制历史总节点，避免完成后的槽位无限复用。"""
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["limits"]["max_total_workers"] = 2
    raw["workers"]["root"]["hooks"] = {}
    raw["workers"]["root"]["tools"] = ["spawn", "report"]
    raw["workers"]["coder"]["hooks"] = {}
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent)

    responder = TemplateResponder(
        {
            "root": [
                tool_chunks([("spawn", {"template": "coder", "task": "A", "wait": True})]),
                tool_chunks([("spawn", {"template": "coder", "task": "B", "wait": True})]),
                tool_chunks([("report", {"verdict": "PASS", "summary": "只能建两个节点"})]),
            ],
            "coder": [tool_chunks([("report", {"verdict": "PASS", "summary": "子完成"})])],
        }
    )
    runtime = Runtime(workflow, FakeProvider(responder), tmpdir())
    runtime.start("任务")

    rejected = runtime.log.query(type="spawn_rejected")
    assert rejected and rejected[0]["reason"] == "max_total_workers"
    assert len(runtime.workers) == 2


def main() -> int:
    return run("历史 worker 总数自检", [("max_total_workers", test_max_total_workers_fence)])


if __name__ == "__main__":
    raise SystemExit(main())
