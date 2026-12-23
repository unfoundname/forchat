"""Run a blocked binary destination beside a ready branch on the same batch plan."""
from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path

from run_case import (
    APPROVED,
    ROOT,
    TASK,
    asset_command_binding,
    fetch_command,
    local_assets,
    protect,
)
from run_team import (
    CHECK,
    COORDINATOR,
    FETCHER,
    REQUEST,
    VERIFIER,
    coordinator_for,
    measure,
    prepare_team,
)

from examples.fixture_handoff import FixtureCoordinatorProvider
from forchat.evaluation import evaluate_definition
from forchat.evaluation_cases import freeze_case, load_case, write_json
from forchat.evaluation_cli import load_baseline, make_provider
from forchat.primitives import EventLog, WorkflowDef
from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.tool_bridge import build

BLOCKED = "blocked_fetcher"
BLOCKED_REQUEST = "blocked-request.json"
BLOCKED_MANIFEST = "blocked/ASSETS.json"
BLOCKED_PATH = "blocked/cover.png"
BLOCKED_COMMAND = ["fixture-asset", "fetch", "blocked-cover"]


def prepare(case, base, approved_bytes):
    prepare_team(case, base, approved_bytes)
    filename = case / "fixture.json"
    fixture = json.loads(filename.read_text(encoding="utf-8"))
    fixture["id"] = "asset-dispatch-output"
    fixture["input"]["task"] = "同批派发两个独立素材分支，并对可以完成的交付做独立验收。"
    fixture["expected"]["worker_verdict"] = "FAIL"
    fixture["expected"]["runtime_limits"]["rounds"] = 36
    write_json(filename, fixture)
    request = json.loads((case / "seed" / REQUEST).read_text(encoding="utf-8"))
    request["manifest"] = BLOCKED_MANIFEST
    request["entries"][APPROVED].update(path=BLOCKED_PATH, fetch_command=BLOCKED_COMMAND)
    write_json(case / "seed" / BLOCKED_REQUEST, request)


def guard(name, raw, scope):
    args = json.loads(raw)
    if name == "bash" and args.get("command") == BLOCKED_COMMAND:
        return "此案例的二进制目标不可写"
    if name in {"write_file", "edit_file"} and args.get("path") == BLOCKED_MANIFEST:
        return None
    return protect(name, raw, scope)


def children_for(outputs, mode, report_outputs=False):
    blocked_task = (TASK.replace(REQUEST, BLOCKED_REQUEST)
                    + " 若下载工具拒绝写入，保留现场，直接 report FAIL，不创建清单或替换文件。")
    declarations = [([BLOCKED_MANIFEST, BLOCKED_PATH], BLOCKED, BLOCKED_REQUEST, blocked_task),
                    (outputs, FETCHER, REQUEST, TASK)]
    return [{"template": name, "task": task, "required_inputs": [request],
             "required_outputs": files[:1] if mode == "manifest-only" else files,
             **({"report_required_outputs": True} if report_outputs and name == FETCHER else {})}
            for files, name, request, task in declarations]


def case_tools(entries, blocked_entries):
    tools = build()

    def transfer(raw):
        selected = blocked_entries if json.loads(raw).get("command") == BLOCKED_COMMAND else entries
        return fetch_command(raw, selected)

    tools["bash"] = (tools["bash"][0], transfer)
    return tools


def dispatch_evidence(attempt, ready):
    log = EventLog(attempt["run_dir"])
    try:
        events = log.read()
    finally:
        log.close()
    created = {row["worker_id"]: row["template"] for row in events if row["type"] == "worker_created"}
    start = next((row["ts"] for row in events if row["type"] == "worker_started"
                  and created.get(row["worker_id"]) == COORDINATOR), None)
    first = next((row["ts"] for row in events if row["type"] == "worker_started"
                  and created.get(row["worker_id"]) == FETCHER), None)
    rejections = [{key: row.get(key) for key in ("template", "path", "reason", "detail")}
                  for row in events if row["type"] == "spawn_rejected"]
    denied = any(row["template"] == BLOCKED and row["path"] == BLOCKED_PATH
                 and row["reason"] == "output_not_writable" for row in rejections)
    blocked_started = any(row["type"] == "worker_started" and created.get(row["worker_id"]) == BLOCKED
                          for row in events)
    return {**ready, "verified": ready["verified"] and denied and not blocked_started,
            "transfer_verified": ready["workflow_outcome"] == "passed" and ready["receipt_matches_outputs"]
            and ready["fetcher"]["transfer_verified"] and denied and not blocked_started,
            "ready_verified": ready["verified"], "blocked_started": blocked_started, "rejected": rejections,
            "ready_started_seconds": round(first - start, 3) if first is not None and start is not None else None}


def run(options, base, requests, approved_bytes):
    output = options.output.resolve()
    output.mkdir(parents=True)
    baseline = load_baseline(options.baseline)
    if baseline is None:
        case = output / "inputs/case"
        prepare(case, base, approved_bytes)
        shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", case.parent / "check_support.py")
    else:
        source = options.baseline.resolve().parent / "inputs/case-001/case"
        case = freeze_case(load_case(source), output / "inputs").root
    request = json.loads((case / "seed" / REQUEST).read_text(encoding="utf-8"))
    entries = request["entries"]
    outputs = [request["manifest"], entries[APPROVED]["path"]]
    if not entries[APPROVED]["source"].startswith(f"{base}/"):
        raise ValueError("Use the same port as the baseline")
    scope = {"checks": [CHECK], "candidate_files": outputs, "baseline_files": [REQUEST, "check_support.py"]}
    blocked_entries = json.loads((case / "seed" / BLOCKED_REQUEST).read_text(encoding="utf-8"))["entries"]
    tools = case_tools(entries, blocked_entries)
    fetchers = {}
    for name, entry in ((FETCHER, entries[APPROVED]), (BLOCKED, blocked_entries[APPROVED])):
        binding = (asset_command_binding(entry, options.reuse_outputs and name == FETCHER)
                   if options.mode == "bound" else entry["fetch_command"])
        fetchers[name] = {"use": FETCHER, "command_scope": [binding]}
    workflow = WorkflowDef.from_dict({
        "name": "asset-dispatch-output", "entry": COORDINATOR,
        "limits": {"shared_workspace": True, "max_workers": 4, "max_concurrent": 2, "max_wall_seconds": 90},
        "workers": {
            COORDINATOR: {"role": "按固定输入并行派发素材分支，并请验收 worker 检查就绪产物。",
                          "can_spawn": [FETCHER, BLOCKED, VERIFIER], "tools": ["spawn_batch", "spawn", "read_worker_report", "report"]},
            **fetchers,
            VERIFIER: {"role": "按给定参数验收素材与清单，结束时调用 report。",
                       "tools": ["run_checks", "report"], "require_checks": True, "check_scope": scope},
        },
    }, case, known_tools=set(tools), worker_catalog=load_worker_catalog())
    provider, default = make_provider()
    children = children_for(outputs, options.mode, options.report_outputs)
    coordinator = coordinator_for(outputs, scope, children=children, completion="FAIL")
    summary = evaluate_definition(
        workflow, [case], subject="asset-dispatch-output", reference=str(case / "fixture.json"),
        output_dir=output / "eval", provider=FixtureCoordinatorProvider(coordinator, provider, COORDINATOR),
        model=os.environ.get("FORCHAT_MODEL") or default, external_tools=tools, skill_loader=lambda _: None,
        repeats=options.repeat, guard=guard, baseline=baseline,
    )
    expected = {"report_artifacts": outputs, "tool_call_limits": {"bash": 1, "web_fetch": 0}}
    attempts = [dispatch_evidence(a, measure(a, requests, entries, outputs, expected)) for a in summary["attempts"]]
    result = {"evaluation": summary["summary_path"], "model": summary["model"], "mode": options.mode,
              "reuse_outputs": options.reuse_outputs, "report_required_outputs": options.report_outputs,
              "attempts": attempts}
    write_json(output / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not all(row["verified"] for row in attempts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--mode", choices=("manifest-only", "path-only", "bound"), required=True)
    parser.add_argument("--reuse-outputs", action="store_true", help="reuse the ready asset only at its frozen SHA-256")
    parser.add_argument("--report-outputs", action="store_true", help="validate declared output paths in the ready worker report")
    parser.add_argument("--port", type=int, default=18636)
    parser.add_argument("--repeat", type=int, default=2)
    options = parser.parse_args()
    if options.reuse_outputs and options.mode != "bound":
        parser.error("--reuse-outputs requires --mode bound")
    if options.report_outputs and options.mode != "bound":
        parser.error("--report-outputs requires --mode bound")
    with local_assets(options.port) as (base, requests, approved_bytes):
        code = run(options, base, requests, approved_bytes)
    raise SystemExit(code)
