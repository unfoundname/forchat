"""Replay the archived duplicate download against the same asset and URL."""
from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from run_case import (
    APPROVED,
    ROOT,
    asset_command_binding,
    fetch_command,
    local_assets,
    prepare,
    protect,
)
from run_team import FETCHER, REQUEST

from forchat.check_evidence import candidate_fingerprints
from forchat.evaluation import evaluate_worker
from forchat.evaluation_cases import load_case, write_json
from forchat.evaluation_cli import make_provider
from forchat.policy import Policy
from forchat.primitives import EventLog, Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build


def captured_calls(run, command):
    log = EventLog(run)
    try:
        worker, = (row["worker_id"] for row in log.read()
                   if row["type"] == "worker_created" and row.get("template") == FETCHER)
        calls = [row["arguments"] for row in log.iter_events("tools") if row["type"] == "tool_call"
                 and row.get("tool") == "bash" and row.get("worker_id") == worker]
    finally:
        log.close()
    if calls != [{"command": command}] * 2:
        raise ValueError("Replay requires two recorded invocations of the same approved command")
    return calls


def replay(folder, seed, entries, calls, requests, *, reuse=False, change=False):
    working = folder / "workspace"
    shutil.copytree(seed, working)
    workspace = RunWorkspace.at(working)
    approved = entries[APPROVED]
    path = approved["path"]
    tools = build()
    tools["bash"] = (tools["bash"][0], lambda raw: fetch_command(raw, entries))
    workflow = WorkflowDef.from_dict({
        "name": "asset-command-replay", "entry": FETCHER, "limits": {"shared_workspace": True},
        "workers": {FETCHER: {
            "role": "Replay the two approved calls and describe the resulting file.",
            "tools": ["bash", "report"], "command_scope": [asset_command_binding(approved, reuse)],
        }},
    }, folder, known_tools=set(tools))

    def respond(messages):
        seen = sum(row["role"] == "tool" for row in messages)
        if seen < len(calls):
            if change and seen == 1:
                (working / path).write_bytes(b"changed after the first download")
            return tool_chunks([("bash", calls[seen])])
        return tool_chunks([("report", {"verdict": "PASS", "summary": "Replay finished", "artifacts": [path]})])

    policy = Policy(working)

    def guard(name, raw, scope):
        return policy.check(name, raw, scope) or protect(name, raw, scope)

    start = len(requests)
    runtime = Runtime(workflow, FakeProvider(respond), folder / "run",
                      workspace=workspace, external_tools=tools, guard=guard)
    try:
        worker = runtime.start("Replay the archived download requests.")
        transfers = [{"route": row["route"], "status": row["status"]} for row in requests[start:]]
        reused = [row["candidate_files"] for row in runtime.log.query(type="command_outputs_reused")]
        hashes = candidate_fingerprints(working, [path])
        expected = {path: approved["sha256"]}
        requested = len([row for row in runtime.log.query(type="tool_call") if row.get("tool") == "bash"])
        expected_reuse = reuse and not change
        correct_route = {"route": urlsplit(approved["source"]).path, "status": 200}
        verified = (worker.status == "done" and requested == 2 and hashes == expected
                    and transfers == [correct_route] * (1 if expected_reuse else 2)
                    and reused == ([expected] if expected_reuse else []))
        return {"verified": verified, "requested_commands": requested, "http_requests": transfers,
                "reuse_receipts": reused, "candidate_files": hashes, "run": str(runtime.dir)}
    finally:
        runtime.log.close()


def live_existing(folder, base, payload, requests):
    case = folder / "inputs/case"
    prepare(case, base, payload)
    shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", case.parent / "check_support.py")
    entries = json.loads((case / "seed" / REQUEST).read_text(encoding="utf-8"))["entries"]
    approved = entries[APPROVED]
    target = case / "seed" / approved["path"]
    target.parent.mkdir(parents=True)
    target.write_bytes(payload)
    tools = build()
    tools["bash"] = (tools["bash"][0], lambda raw: fetch_command(raw, entries))
    catalog = load_worker_catalog()
    catalog.entries[FETCHER]["command_scope"] = [asset_command_binding(approved, True)]
    provider, default = make_provider()
    start = len(requests)
    evaluation = evaluate_worker(FETCHER, [case], output_dir=folder / "eval", provider=provider,
                                 model=os.environ.get("FORCHAT_MODEL") or default,
                                 external_tools=tools, guard=protect, catalog=catalog)
    attempt, = evaluation["attempts"]
    log = EventLog(attempt["run_dir"])
    try:
        reused = log.query(type="command_outputs_reused")
    finally:
        log.close()
    reused_exactly = [row["candidate_files"] for row in reused] == [{approved["path"]: approved["sha256"]}]
    return {"verified": attempt["outcome"] == "passed" and reused_exactly and len(requests) == start,
            "outcome": attempt["outcome"], "model": evaluation["model"], "http_requests": requests[start:],
            "reuse_receipts": [row["candidate_files"] for row in reused], "report": attempt["worker"]["report"],
            "evaluation": evaluation["summary_path"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evaluation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18636)
    parser.add_argument("--live-existing", action="store_true", help="also evaluate a real model with a matching file already present")
    args = parser.parse_args()
    evaluation = args.evaluation.resolve()
    case = load_case(evaluation.parent / "inputs/case-001/case")
    first = json.loads(evaluation.read_text(encoding="utf-8"))["attempts"][0]
    entries = json.loads((case.seed / REQUEST).read_text(encoding="utf-8"))["entries"]
    approved = entries[APPROVED]
    calls = captured_calls(first["run_dir"], approved["fetch_command"])
    output = args.output.resolve()
    output.mkdir(parents=True)
    with local_assets(args.port) as (base, requests, payload):
        if not approved["source"].startswith(f"{base}/"):
            raise ValueError("Use the archived case's local port")
        rows = {
            name: replay(output / name, case.seed, entries, calls, requests, reuse=reuse, change=change)
            for name, reuse, change in (("original", False, False), ("reuse", True, False), ("changed", True, True))
        }
        live = live_existing(output / "live", base, payload, requests) if args.live_existing else None
    summary = {"scope": "recorded model calls replayed through ForChat", "source": first["run_dir"],
               "fixture_sha256": case.fingerprint["sha256"], "calls": calls, "phases": rows}
    if live is not None:
        summary["live_existing"] = live
    write_json(output / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    verified = all(row["verified"] for row in rows.values())
    return int(not (verified and (live is None or live["verified"])))


if __name__ == "__main__":
    raise SystemExit(main())
