"""Measure startup using the same Runtime, files and scripted provider.

    python examples/startup-case/benchmark.py --output .runs/startup-ready --repeat 3 --require-early
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import statistics
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.path.insert(0, str(CASE.parents[1]))

from forchat.policy import Policy  # noqa: E402
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef  # noqa: E402
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks  # noqa: E402
from forchat.tool_bridge import build  # noqa: E402


def _report(verdict, summary):
    return ("report", {"verdict": verdict, "summary": summary})


def _check(name, script, *args):
    return ("run_checks", {"checks": [{"name": name, "script": script, "args": list(args)}]})


def _child(template, task, *inputs):
    return {"template": template, "task": task, "required_inputs": list(inputs)}


def _responder(until):
    """Supply stable model choices; the Runtime performs all actual dispatch."""
    return TemplateResponder({
        "root": [
            tool_chunks([("spawn_batch", {"children": [
                _child("boot", "simulate service startup"),
                _child("prepare", "prepare available specification"),
            ]})]),
            tool_chunks([("wait_workers", {"worker_ids": ["n002-boot", "n003-prepare"], "until": until})]),
            tool_chunks([("spawn_batch", {"children": [
                _child("visual", "render the reference", "missing-reference.png"),
                _child("core", "implement from the ready specification", "spec.txt"),
            ]})]),
            tool_chunks([("wait_workers", {"worker_ids": ["n002-boot", "n004-core"]})]),
            tool_chunks([("spawn_batch", {"children": [
                _child("network", "verify that the core artifact integrates with the service", "service.ready", "core.txt"),
            ]})]),
            tool_chunks([("wait_workers", {})]),
            tool_chunks([_report("FAIL", "Core and network accepted. Visual work is blocked by its reference.")]),
        ],
        "boot": [
            tool_chunks([_check("service ready", "checks/boot.py")]),
            tool_chunks([_report("PASS", "service ready")]),
        ],
        "prepare": [
            tool_chunks([("write_file", {"path": "spec.txt", "content": "answer=42\n"}),
                         _report("PASS", "spec ready")]),
        ],
        "core": [
            tool_chunks([("read", {"path": "spec.txt"})]),
            tool_chunks([("write_file", {"path": "core.txt", "content": "answer=42\n"}),
                         _check("core acceptance", "checks/accept.py", "core")]),
            tool_chunks([_report("PASS", "core artifact accepted")]),
        ],
        "network": [
            tool_chunks([("write_file", {"path": "network.txt", "content": "connected=1\n"}),
                         _check("network acceptance", "checks/accept.py", "network")]),
            tool_chunks([_report("PASS", "network artifact accepted")]),
        ],
    })


def measure(work: Path, until: str = "any") -> dict:
    workspace = RunWorkspace.at(work / "workspace")
    shutil.copytree(CASE / "checks", workspace.root / "checks")
    tools = build()
    workflow = WorkflowDef.load(CASE / "workflow.json", known_tools=set(tools))
    runtime = Runtime(workflow, FakeProvider(_responder(until)), work / "run",
                      model="fake", external_tools=tools, workspace=workspace,
                      guard=Policy(workspace.root).check)
    root = runtime.start("launch independent ready work before the slow service is ready")
    events = runtime.log.read()
    ids = {w.template: w.id for w in runtime.workers.values()}
    assert set(ids) == {"root", "boot", "prepare", "core", "network"}, ids
    assert root.report.verdict == "FAIL"

    def event(kind, template, **fields):
        return next(e for e in events if e["type"] == kind and e.get("worker_id") == ids[template]
                    and all(e.get(k) == v for k, v in fields.items()))

    start = event("worker_started", "root")["ts"]
    service = event("checks_result", "boot", passed=True)["ts"]
    implementation = event("worker_started", "core")["ts"]
    accepted = event("checks_result", "core", passed=True)["ts"]
    network = event("worker_started", "network")["ts"]
    network_accepted = event("checks_result", "network", passed=True)["ts"]
    blocked = event("spawn_rejected", "root", path="missing-reference.png", reason="input_unavailable")
    assert service <= network < network_accepted
    assert implementation <= accepted < network_accepted
    return {
        "run_dir": str(runtime.dir.resolve()), "wait_until_requested": until,
        "spec_ready_seconds": round(event("worker_done", "prepare", status="done")["ts"] - start, 4),
        "service_ready_seconds": round(service - start, 4),
        "first_implementation_seconds": round(implementation - start, 4),
        "first_accepted_artifact_seconds": round(accepted - start, 4),
        "service_dependent_start_seconds": round(network - start, 4),
        "missing_reference": blocked["path"], "missing_reference_worker_created": False,
        "core_accepted_before_service_ready": accepted < service,
        "artifact_sha256": hashlib.sha256((workspace.root / "core.txt").read_bytes()).hexdigest(),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--until", choices=("all", "any"), default="any")
    parser.add_argument("--require-early", action="store_true")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat requires at least one run")
    args.output.mkdir(parents=True, exist_ok=True)
    attempts = [measure(args.output / f"trial-{index:02d}", args.until)
                for index in range(1, args.repeat + 1)]
    medians = {key: round(statistics.median(row[key] for row in attempts), 4) for key in (
        "first_implementation_seconds", "first_accepted_artifact_seconds", "service_ready_seconds",
        "service_dependent_start_seconds",
    )}
    summary = {"scope": "isolated runtime startup case; no live model", "attempts": attempts, "medians": medians}
    (args.output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return int(args.require_early and not all(row["core_accepted_before_service_ready"] for row in attempts))


if __name__ == "__main__":
    raise SystemExit(main())
