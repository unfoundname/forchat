"""Compare a dispatched fetcher and an independent verifier on a frozen case."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from run_case import (
    APPROVED,
    HERE,
    MANIFEST,
    ROOT,
    TASK,
    fetch_command,
    local_assets,
    prepare,
    proof,
    protect,
)

from examples.fixture_handoff import FixtureCoordinatorProvider, report_reads
from forchat.check_evidence import candidate_fingerprints, read_check_evidence
from forchat.evaluation import evaluate_definition
from forchat.evaluation_cases import write_json
from forchat.evaluation_cli import load_baseline, make_provider
from forchat.evaluation_evidence import delivery_checks
from forchat.primitives import EventLog, WorkflowDef
from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build

REQUEST = "asset-request.json"
VERIFIER = "asset_verifier"
FETCHER = "asset_fetcher"
COORDINATOR = "asset_coordinator"
CHECK = {"name": "素材和来源清单", "script": "checks/asset.py", "args": ["--delivery-only"]}


def prepare_team(case, base, approved_bytes):
    prepare(case, base, approved_bytes)
    (case / "seed/checks").mkdir()
    shutil.copyfile(HERE / "grade.py", case / "seed" / CHECK["script"])
    shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", case / "seed/check_support.py")
    path = case / "fixture.json"
    fixture = json.loads(path.read_text(encoding="utf-8"))
    fixture["id"] = "asset-delivery-team"
    fixture["input"]["task"] = "派发素材 worker，随后派独立验收 worker 按冻结基准核对交付。"
    fixture["expected"]["worker_verdict"] = "PASS"
    fixture["expected"]["runtime_limits"]["rounds"] = 24
    write_json(path, fixture)


def coordinator_for(outputs, scope, *, children=None, completion="PASS"):
    incomplete = "FAIL" if completion == "PASS" else "FAIL"

    def respond(messages):
        replies = [row["content"] for row in messages if row["role"] == "tool"]
        if not replies:
            if children is not None:
                return tool_chunks([("spawn_batch", {"children": children, "wait": True})])
            return tool_chunks([("spawn", {"template": FETCHER, "task": TASK, "wait": True,
                                           "required_inputs": [REQUEST], "required_outputs": [MANIFEST]})])
        if len(replies) == 1:
            task = ("执行下面完整的 run_checks 参数，核对实际素材、来源和授权。"
                    "验收通过后 report PASS，include_check_receipt=true。失败按实际检查报告。\n"
                    + json.dumps(scope, ensure_ascii=False))
            return tool_chunks([("spawn", {"template": VERIFIER, "task": task, "wait": True,
                                           "required_inputs": outputs})])
        if len(replies) == 2:
            ids = (re.search(rf"\bn\d+-{template}\b", reply)
                   for template, reply in zip((FETCHER, VERIFIER), replies, strict=True))
            return tool_chunks([("read_worker_report", {"worker_id": match[0] if match else "unavailable"})
                                for match in ids])
        try:
            fetcher, verifier = (json.loads(value) for value in replies[-2:])
        except ValueError:
            fetcher, verifier = {}, {}
        accepted = (fetcher.get("verdict") == "FAIL" and set(fetcher.get("artifacts", [])) == set(outputs)
                    and verifier.get("verdict") == "PASS"
                    and set(verifier.get("check_receipt", {}).get("candidate_files", {})) == set(outputs))
        return tool_chunks([("report", {"verdict": completion if accepted else incomplete,
                                        "summary": "任务素材交付通过独立检查" if accepted else "素材交付或验收回执不完整",
                                        "artifacts": outputs if accepted else []})])
    return FakeProvider(respond)


def measure(attempt, requests, entries, outputs, expected):
    log = EventLog(attempt["run_dir"])
    try:
        events = log.read()
        reports = {report.get("template"): report for report in report_reads(log)}
        checked = [row for row in log.iter_events("tools") if row["type"] == "tool_result"
                   and row.get("tool") == "run_checks"]
    finally:
        log.close()
    fetcher = reports.get(FETCHER, {})
    verifier = reports.get(VERIFIER, {})
    child_id = fetcher.get("worker_id")
    fetch_checks = delivery_checks(expected, fetcher or None, events, child_id)
    child_events = [event for event in events if event.get("worker_id") == child_id]
    rounds = sum(event["type"] == "round_start" for event in child_events)
    child_start = next((event["ts"] for event in child_events if event["type"] == "worker_started"), None)
    stopped = next((event for event in reversed(child_events) if event["type"] == "worker_done"), {})
    child_wall = round(stopped["ts"] - child_start, 3) if stopped and child_start is not None else None
    delivered = (fetcher.get("verdict") == "FAIL" and stopped.get("reason") == "stop"
                 and attempt["checks"]["status"] == "pass")
    child_attempt = {**attempt, "outcome": "passed" if delivered else "failed",
                     "worker": {"id": child_id, "report": fetcher}, "runtime_checks": fetch_checks,
                     "runtime": {"rounds": rounds}}
    fetch = proof(child_attempt, requests, entries)
    fetch.pop("seconds")
    fetch.pop("checked_delivery_seconds")
    fetch["worker_seconds"] = child_wall
    receipt = verifier.get("check_receipt") or {}
    matching = bool(verifier.get("verdict") == "PASS" and receipt and
                    receipt.get("candidate_files") == candidate_fingerprints(Path(attempt["workspace"]), outputs))
    start = next((row["ts"] for row in events if row["type"] == "worker_started"), None)
    first_check = next((row["ts"] for row in checked if row.get("worker_id") == verifier.get("worker_id")
                        and (evidence := read_check_evidence(row["result"])) is not None
                        and not evidence["failed"] and evidence.get("candidate_files") == receipt.get("candidate_files")), None)
    return {"verified": attempt["outcome"] == "passed" and fetch["verified"] and matching,
            "workflow_outcome": attempt["outcome"], "fetcher": fetch, "receipt_matches_outputs": matching,
            "first_checked_seconds": round(first_check - start, 3) if matching and first_check and start else None,
            "seconds": round(attempt["wall_seconds"], 3), "run": attempt["run_dir"]}


def run(options, base, requests, approved_bytes):
    output = options.output.resolve()
    output.mkdir(parents=True)
    case = output / "inputs/case"
    baseline = None
    if options.baseline:
        previous = json.loads((options.baseline / "summary.json").read_text(encoding="utf-8"))
        baseline = load_baseline(Path(previous["evaluation"]))
        shutil.copytree(options.baseline / "inputs/case", case)
    else:
        prepare_team(case, base, approved_bytes)
    shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", case.parent / "check_support.py")
    request = json.loads((case / "seed" / REQUEST).read_text(encoding="utf-8"))
    entries = request["entries"]
    if any(urlsplit(entry["source"]).netloc != urlsplit(base).netloc for entry in entries.values()):
        raise ValueError("Use the same port as the baseline")
    outputs = [request["manifest"], entries[APPROVED]["path"]]
    scope = {"checks": [CHECK], "candidate_files": outputs, "baseline_files": [REQUEST, "check_support.py"]}
    tools = build()
    tools["bash"] = (tools["bash"][0], lambda raw: fetch_command(raw, entries))
    fetch = {"use": FETCHER}
    if options.scoped_command:
        fetch["command_scope"] = [entries[APPROVED]["fetch_command"]]
    workflow = WorkflowDef.from_dict({
        "name": "asset-delivery-team", "entry": COORDINATOR,
        "limits": {"shared_workspace": True, "max_workers": 3, "max_wall_seconds": 90},
        "workers": {
            COORDINATOR: {"role": "派发固定的素材交付和独立验收。", "can_spawn": [FETCHER, VERIFIER],
                          "tools": ["spawn", "read_worker_report", "report"]},
            FETCHER: fetch,
            VERIFIER: {"role": "按给定参数验收素材与清单，结束时调用 report。",
                       "tools": ["run_checks", "report"], "require_checks": True, "check_scope": scope},
        },
    }, case, known_tools=set(tools), worker_catalog=load_worker_catalog())
    provider, default = make_provider()
    summary = evaluate_definition(
        workflow, [case], subject="asset-delivery-team", reference=str(case / "fixture.json"),
        output_dir=output / "eval", provider=FixtureCoordinatorProvider(coordinator_for(outputs, scope), provider, COORDINATOR),
        model=os.environ.get("FORCHAT_MODEL") or default, external_tools=tools, skill_loader=lambda _: None,
        repeats=options.repeat, guard=protect, baseline=baseline,
    )
    expected = {"report_artifacts": outputs, "tool_call_limits": {"bash": 1, "web_fetch": 0}}
    attempts = [measure(attempt, requests, entries, outputs, expected) for attempt in summary["attempts"]]
    result = {"evaluation": summary["summary_path"], "model": summary["model"],
              "scoped_command": options.scoped_command, "attempts": attempts}
    write_json(output / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not all(row["verified"] for row in attempts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--port", type=int, default=18636)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--scoped-command", action="store_true")
    options = parser.parse_args()
    with local_assets(options.port) as (base, requests, approved_bytes):
        code = run(options, base, requests, approved_bytes)
    raise SystemExit(code)
