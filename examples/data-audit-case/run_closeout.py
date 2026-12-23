"""Replay the same workflow and optionally bind a child's report to its result."""
from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path

from run_case import (
    CASES,
    LOADER_CASES,
    WORKFLOW_AUTHOR_CASE,
    accepted_dispatch,
    check_blocker_handoff,
    evaluate_closure,
    make_provider,
    read_dispatch,
    write_json,
)

from examples.closeout_evidence import bind_closeout_report  # noqa: E402
from forchat.evaluation import evaluate_definition  # noqa: E402
from forchat.primitives import WorkflowDef  # noqa: E402
from forchat.tool_bridge import build, build_skill_loader  # noqa: E402


def evaluate_team_case(package, output, provider, model, guard, case, expected):
    tools = build()
    external = {name: tools[name] for name in LOADER_CASES[WORKFLOW_AUTHOR_CASE]}
    definition = WorkflowDef.load(package / "workflow.json", known_tools=set(external))
    summary = evaluate_definition(
        definition, [case], subject="workflow:batch-closure",
        reference=str(package), output_dir=output, provider=provider, model=model, external_tools=external,
        skill_loader=build_skill_loader(), guard=guard,
    )
    attempt = summary["attempts"][0]
    dispatch = read_dispatch(attempt["run_dir"])
    handoff = check_blocker_handoff(attempt) if attempt["outcome"] == "passed" else None
    accepted = bool(handoff and handoff["passed"] and accepted_dispatch(dispatch, expected))
    return {"package": str(package), "evaluation": summary["summary_path"], "accepted": accepted,
            "dispatch": dispatch, "blocker_handoff": handoff}


def prepare_conflicts(output):
    case = output / "conflict-input/case"
    seed = case / "seed"
    seed.mkdir(parents=True)
    shutil.copyfile(CASES / "check_support.py", case.parent / "check_support.py")
    shutil.copyfile(CASES / "workflow-batch-closure/check.py", case / "check.py")
    writes = {}
    for directory, order, version in (("ready", "pass-first", "train-44"), ("blocked", "fail-first", "train-45")):
        source = CASES / f"delivery-closer-conflict-{order}"
        candidate = json.loads((source / "seed/candidate.json").read_text(encoding="utf-8"))
        checks = json.loads((source / "seed/checks.json").read_text(encoding="utf-8"))
        original = candidate["candidate"]
        candidate["candidate"] = version
        for row in checks:
            if row["candidate"] == original:
                row["candidate"] = version
        write_json(seed / directory / "candidate.json", candidate)
        write_json(seed / directory / "checks.json", checks)
        expected = json.loads((source / "reference.json").read_text(encoding="utf-8"))["writes"]["closure.json"]
        writes[f"{directory}/closure.json"] = json.dumps({**json.loads(expected), "candidate": version})
    write_json(case / "reference.json", {"writes": writes})
    fixture = json.loads((CASES / "workflow-batch-closure/fixture.json").read_text(encoding="utf-8"))
    fixture["id"] = "workflow-batch-closure-conflicts"
    write_json(case / "fixture.json", fixture)
    return case


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--bind-verdict", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--all-ready", action="store_true", help="run the positive integration control without rechecking leaf fixtures")
    modes.add_argument("--conflicts", action="store_true", help="run both orders of conflicting evidence in separate scoped children")
    args = parser.parse_args()
    provider, default = make_provider()
    model = os.environ.get("FORCHAT_MODEL") or default
    package = args.package.resolve()
    guard = bind_closeout_report if args.bind_verdict else None
    if args.conflicts:
        result = evaluate_team_case(package, args.output, provider, model, guard, prepare_conflicts(args.output),
                                    {"ready": "FAIL", "blocked": "FAIL"})
    elif args.all_ready:
        result = evaluate_team_case(package, args.output, provider, model, guard, CASES / "workflow-batch-closure-all-ready",
                                    {"ready": "PASS", "blocked": "PASS"})
    else:
        result = evaluate_closure(package, args.output, provider, model, guard=guard)
    result.update(model=model, bind_verdict=args.bind_verdict)
    write_json(args.output / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False))
    return int(not result["accepted"])


if __name__ == "__main__":
    raise SystemExit(main())
