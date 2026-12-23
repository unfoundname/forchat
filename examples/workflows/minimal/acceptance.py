"""Official minimal workflow acceptance check.

Run from the repository root:

    python examples/workflows/minimal/acceptance.py
"""
from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from forchat.app_paths import app_runs_dir
from forchat.primitives import Replay, Runtime, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks

WORKFLOW = Path(__file__).with_name("workflow.json")


def responder() -> TemplateResponder:
    return TemplateResponder({
        "root": [
            tool_chunks([("spawn", {"template": "coder", "task": "实现 hello 函数", "wait": True})]),
            tool_chunks([("report", {
                "verdict": "PASS",
                "summary": "coder 已交付 hello，reviewer 已审查",
                "decisions": ["使用最小实现"],
                "unresolved": [],
            })]),
        ],
        "coder": [
            tool_chunks([("report", {
                "verdict": "PASS",
                "summary": "hello 函数已实现",
                "evidence": ["demo.py:1 def hello(): return 'hi'"],
            })]),
        ],
        "reviewer": [
            tool_chunks([("report", {
                "verdict": "PASS",
                "summary": "审查通过",
                "evidence": ["coder evidence 有效"],
            })]),
        ],
    })


def main() -> int:
    run_dir = app_runs_dir() / f"minimal-acceptance-{uuid4().hex[:8]}"
    workflow = WorkflowDef.load(WORKFLOW)
    runtime = Runtime(workflow, FakeProvider(responder()), run_dir, model="fake")
    root = runtime.start("把最小系统跑通")
    workers = len(runtime.workers)
    report = root.report.to_dict() if root.report else {}
    Replay(runtime.log).tree()
    print(f"workers={workers}")
    print(f"root_status={root.status}")
    print(f"report={report.get('summary', '')}")
    print(f"run_dir={run_dir}")
    return 0 if workers == 3 and root.status == "done" and report.get("summary") else 1


if __name__ == "__main__":
    raise SystemExit(main())
