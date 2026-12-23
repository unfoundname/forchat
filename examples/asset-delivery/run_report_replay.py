"""Replay a real misreferenced report with the same already-produced files."""
from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path

from run_case import APPROVED, asset_command_binding, protect
from run_team import COORDINATOR, FETCHER, REQUEST

from examples.fixture_handoff import FixtureCoordinatorProvider
from forchat.check_evidence import candidate_fingerprints
from forchat.checks import run_python_checks
from forchat.evaluation_artifacts import run_case_checks
from forchat.evaluation_cases import load_case, write_json
from forchat.evaluation_cli import make_provider
from forchat.policy import Policy
from forchat.primitives import EventLog, Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build


class FirstReport:
    def __init__(self, original, provider):
        self.original = original
        self.provider = provider
        self.correction_tools = []

    def stream(self, model, messages, tools=None):
        if not any(row["role"] == "tool" for row in messages):
            return iter(tool_chunks([("report", self.original)]))
        self.correction_tools.append([spec["function"]["name"] for spec in tools or []])
        return self.provider.stream(model, messages, tools)


def original_report(attempt):
    log = EventLog(attempt["run_dir"])
    try:
        worker, = (row["worker_id"] for row in log.read() if row["type"] == "worker_created"
                   and row.get("template") == FETCHER)
        return next(row["arguments"] for row in log.iter_events("tools") if row["type"] == "tool_call"
                    and row.get("tool") == "report" and row.get("worker_id") == worker)
    finally:
        log.close()


def replay(folder, case, attempt, original, request, provider, model, *, gated):
    working = folder / "workspace"
    shutil.copytree(case.seed, working)
    entry = request["entries"][APPROVED]
    outputs = [request["manifest"], entry["path"]]
    for path in outputs:
        target = working / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(attempt["workspace"]) / path, target)
    before = candidate_fingerprints(working, outputs)
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "asset-report-replay", "entry": COORDINATOR, "limits": {"shared_workspace": True},
        "workers": {
            COORDINATOR: {"role": "Replay the asset handoff.", "can_spawn": [FETCHER], "tools": ["spawn", "report"]},
            FETCHER: {"use": FETCHER, "command_scope": [asset_command_binding(entry)]},
        },
    }, folder, known_tools=set(tools), worker_catalog=load_worker_catalog())
    coordinator = FakeProvider([
        tool_chunks([("spawn", {"template": FETCHER, "task": "提交已有素材与清单的报告。", "wait": True,
                                "required_inputs": [REQUEST], "required_outputs": outputs,
                                "report_required_outputs": gated})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "Replay recorded"})]),
    ])
    child_provider = FirstReport(original, provider)
    policy = Policy(working)

    def guard(name, raw, scope):
        return policy.check(name, raw, scope) or protect(name, raw, scope)

    runtime = Runtime(workflow, FixtureCoordinatorProvider(coordinator, child_provider, COORDINATOR),
                      folder / "run", workspace=RunWorkspace.at(working), model=model, external_tools=tools, guard=guard)
    try:
        runtime.start("Replay the captured report on unchanged outputs.")
        child, = (worker for worker in runtime.workers.values() if worker.template == FETCHER)
        results = [e for e in runtime.log.query(type="tool_result", worker_id=child.id)
                   if e.get("tool") == "report" and e["result"] == "report 已记录"]
        rejections = runtime.log.query(type="report_rejected", worker_id=child.id)
        calls = runtime.log.query(type="tool_call", worker_id=child.id)
        checks = run_case_checks(case.checks, working, 30, case.root, run_python_checks)
        unchanged = before == candidate_fingerprints(working, outputs) and before is not None
        handoff = child.report.verdict == original["verdict"] and set(child.report.artifacts) == set(outputs)
        passed = (len(results) == 1 and unchanged and checks["status"] == "pass"
                  and handoff == gated and all(call["tool"] == "report" for call in calls)
                  and child_provider.correction_tools == ([["report"]] if gated else []))
        return {"verified": passed, "handoff": handoff, "report": child.report.to_dict(),
                "rejections": [row.get("error") for row in rejections],
                "correction_tools": child_provider.correction_tools,
                "unchanged_bytes": unchanged, "independent_checks": checks["status"], "run": str(runtime.dir)}
    finally:
        runtime.log.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evaluation", type=Path, required=True)
    parser.add_argument("--attempt", type=int, default=2)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = json.loads(args.evaluation.read_text(encoding="utf-8"))
    attempt = result["attempts"][args.attempt - 1]
    case = load_case(args.evaluation.resolve().parent / "inputs/case-001/case")
    request = json.loads((case.seed / REQUEST).read_text(encoding="utf-8"))
    original = original_report(attempt)
    if REQUEST not in original.get("artifacts", []):
        raise ValueError("The selected report must incorrectly cite the frozen input")
    output = args.output.resolve()
    output.mkdir(parents=True)
    provider, default = make_provider()
    model = os.environ.get("FORCHAT_MODEL") or default
    rows = {key: replay(output / key, case, attempt, original, request, provider, model, gated=gated)
            for key, gated in (("original", False), ("corrected", True))}
    summary = {"model": model, "archived_report_run": attempt["run_dir"], "phases": rows}
    write_json(output / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return int(not all(row["verified"] for row in rows.values()))


if __name__ == "__main__":
    raise SystemExit(main())
