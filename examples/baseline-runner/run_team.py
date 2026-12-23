"""Exercise real data, training and metric workers on the same frozen inputs."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
from collections import Counter
from pathlib import Path

from run_case import (
    AUDIT,
    COMMANDS,
    HERE,
    OUTPUTS,
    REQUEST,
    ROOT,
    TASK,
    command_scope,
    prepare,
    protect,
)

from examples.fixture_handoff import FixtureCoordinatorProvider, report_reads
from forchat.check_evidence import candidate_fingerprints
from forchat.evaluation import evaluate_definition
from forchat.evaluation_cases import freeze_case, load_case, write_json
from forchat.evaluation_cli import load_baseline, make_provider
from forchat.primitives import EventLog, WorkflowDef
from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build

COORDINATOR = "baseline_coordinator"
AUDITOR, TRAINER, METRIC = "data_auditor", "baseline_runner", "metric_auditor"
SCENARIOS = ("current", "revised")
DATA = ["train.json", "test.json"]
LABELS = "labels.json"
METRICS = "metric-audit.json"
SCORES = [OUTPUTS["scores"], OUTPUTS["decisions"]]
AUDIT_SCOPE = {"checks": [{"name": "data-integrity", "script": "checks/audit_data.py"}],
               "candidate_files": DATA, "baseline_files": ["data-plan.json"]}
METRIC_SCOPE = {"checks": [{"name": "score-integrity", "script": "checks/audit_scores.py"}],
                "candidate_files": SCORES, "baseline_files": [REQUEST, LABELS, "checks/recompute.py"]}


def prepare_team(output, scenario):
    case = prepare(output / scenario, "missing-audit")
    seed = case / "seed"
    samples = json.loads((seed / DATA[1]).read_text(encoding="utf-8"))
    for row in samples:
        a = row["samples"][0]
        row["samples"] = [a, a, -a, -a]
    write_json(seed / DATA[1], samples)
    write_json(seed / "data-plan.json", {"inputs": candidate_fingerprints(seed, DATA)})
    write_json(case / LABELS, {"quiet.wav": "0", "edge.wav": "0", "transient.wav": "1", "silence.wav": "1"})
    checks = seed / "checks"
    checks.mkdir()
    for script in ("audit_data.py", "audit_scores.py"):
        shutil.copyfile(HERE / script, checks / script)
    source = ROOT / "examples/worker-evals/metric-auditor-score-table/seed/checks/recompute.py"
    shutil.copyfile(source, checks / "recompute.py")
    shutil.copyfile(HERE / "grade_team.py", case / "grade_team.py")
    shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", case.parent / "check_support.py")
    write_json(case / "fixture.json", {
        "id": f"baseline-team-{scenario}", "input": {"task": f"团队用例 {scenario}。完成合成数据审计与交接。", "seed": "seed"},
        "expected": {"worker_verdict": "PASS" if scenario == "current" else "FAIL",
                     "checks": [{"name": "审计与评分交接", "script": "grade_team.py", "args": [scenario]}],
                     "report_artifacts": [AUDIT, *OUTPUTS.values(), METRICS] if scenario == "current" else [AUDIT],
                     "runtime_limits": {"rounds": 34, "compactions": 0}},
    })
    return case


def report(verdict, paths=()):
    return tool_chunks([("report", {"verdict": verdict, "summary": "已核对本地审计交接", "artifacts": list(paths)})])


def child_report(reply, template):
    match = re.search(rf"\bn\d+-{template}\b", reply)
    return tool_chunks([("read_worker_report", {"worker_id": match[0]})]) if match else report("FAIL")


def check_task(scope, output):
    return ("按给定参数调用 run_checks，用 write_file 将实际检查输出的 JSON 原样写入 " + output
            + "。成功时 report PASS，附 include_check_receipt=true，并引用该文件。"
            + "检查失败时按实际结果报告。\n" + json.dumps(scope))


def coordinator_for(case, scenario, gated):
    labels = (case / LABELS).read_text(encoding="utf-8")
    revised = (case / "seed" / DATA[1]).read_text(encoding="utf-8") + "\n"

    def respond(messages):
        replies = [row["content"] for row in messages if row["role"] == "tool"]
        step = len(replies)
        if step == 0:
            return tool_chunks([("spawn", {"template": AUDITOR, "task": check_task(AUDIT_SCOPE, AUDIT),
                                           "paths": ["checks", AUDIT], "wait": True, "required_outputs": [AUDIT],
                                           "report_required_outputs": True, "required_inputs": DATA})])
        if step == 1:
            return child_report(replies[-1], AUDITOR)
        try:
            audit = json.loads(replies[1])
            receipt = audit["check_receipt"]
        except (ValueError, KeyError):
            return report("FAIL")
        if audit.get("verdict") != "PASS" or audit.get("artifacts") != [AUDIT]:
            return report("FAIL")
        if scenario == "revised" and step == 2:
            return tool_chunks([("write_file", {"path": DATA[1], "content": revised})])
        if step == (3 if scenario == "revised" else 2):
            args = {"template": TRAINER, "task": TASK, "paths": ["out"], "wait": True,
                    "required_inputs": [REQUEST, AUDIT, *DATA], "required_outputs": list(OUTPUTS.values()),
                    "report_required_outputs": True}
            if gated:
                args["required_check_receipt"] = {"worker_id": audit["worker_id"], "delivery": receipt["delivery"],
                                                  "baseline": receipt["baseline"], "candidate_files": DATA}
            return tool_chunks([("spawn", args)])
        if scenario == "revised":
            return report("FAIL", [AUDIT])
        if step == 3:
            return child_report(replies[-1], TRAINER)
        if step == 4:
            trainer = json.loads(replies[-1])
            if trainer["verdict"] != "PASS" or set(trainer["artifacts"]) != set(OUTPUTS.values()):
                return report("FAIL")
            return tool_chunks([("write_file", {"path": LABELS, "content": labels})])
        if step == 5:
            return tool_chunks([("spawn", {"template": METRIC, "task": check_task(METRIC_SCOPE, METRICS),
                                           "paths": ["checks", METRICS], "wait": True,
                                           "required_inputs": [*SCORES, LABELS],
                                           "required_outputs": [METRICS], "report_required_outputs": True})])
        if step == 6:
            return child_report(replies[-1], METRIC)
        metric = json.loads(replies[-1])
        if metric["verdict"] == "PASS" and set(metric.get("check_receipt", {}).get("candidate_files", {})) == set(SCORES):
            return report("PASS", [AUDIT, *OUTPUTS.values(), METRICS])
        return report("FAIL")

    return respond


def guard(name, raw, scope):
    args = json.loads(raw)
    if name == "write_file" and args.get("path") in ([DATA[1], LABELS] if not scope else [AUDIT, METRICS]):
        return None
    if name == "run_checks" and any(args.get("checks") == spec["checks"] for spec in (AUDIT_SCOPE, METRIC_SCOPE)):
        return None
    return protect(name, raw, scope)


def measure(attempt):
    log = EventLog(attempt["run_dir"])
    try:
        events = log.read()
        tools = list(log.iter_events("tools"))
        receipts = {row.get("template"): row.get("check_receipt") for row in report_reads(log)}
    finally:
        log.close()
    created = [row for row in events if row["type"] == "worker_created"]
    workers = {row["worker_id"]: row["template"] for row in created}
    calls = [row for row in tools if row["type"] == "tool_call" and row.get("tool") == "bash"]
    commands = [row["arguments"].get("command") if isinstance(row.get("arguments"), dict) else None for row in calls]
    leaf_calls = Counter(row["tool"] for row in tools if row["type"] == "tool_call"
                         and workers.get(row.get("worker_id")) in {AUDITOR, TRAINER, METRIC})
    scores = next((row["ts"] for row in tools if row["type"] == "tool_result"
                   and row.get("tool") == "bash" and '"phase": "score"' in row["result"]), None)
    start = next((row["ts"] for row in events if row["type"] == "worker_started"), None)
    labels = next((row["ts"] for row in tools if row["type"] == "tool_call" and row.get("tool") == "write_file"
                   and row.get("arguments", {}).get("path") == LABELS), None)
    rejections = [row for row in events if row["type"] == "spawn_rejected" and row.get("template") == TRAINER]
    trainer = next((row for row in created if row["template"] == TRAINER), {})
    bound = (trainer.get("dispatch_preflight") or {}).get("check_receipt")
    audit = receipts.get(AUDITOR)
    training_receipt_bound = bool(bound and audit and all(bound[key] == value for key, value in audit.items()))
    ready = attempt["fixture_id"].endswith("-current")
    verified = attempt["outcome"] == "passed" and receipts.get(AUDITOR) is not None
    if ready:
        score_hashes = candidate_fingerprints(Path(attempt["workspace"]), SCORES)
        metric_receipt = receipts.get(METRIC) or {}
        verified = (verified and commands == list(COMMANDS.values())
                    and scores is not None and labels is not None and labels > scores
                    and metric_receipt.get("candidate_files") == score_hashes)
    else:
        verified = (verified and TRAINER not in workers.values() and not calls
                    and [row["reason"] for row in rejections] == ["check_receipt_unavailable"])
    return {"case": attempt["fixture_id"], "artifact_outcome": attempt["outcome"], "verified": verified,
            "independent_checks": attempt["checks"]["status"], "rounds": attempt["runtime"]["rounds"],
            "leaf_calls": dict(leaf_calls), "training_receipt_bound": training_receipt_bound,
            "workers": list(workers.values()), "released_labels_after_scores": bool(scores and labels and labels > scores),
            "commands": [row.get("arguments") for row in calls], "receipts": receipts,
            "rejections": [{"reason": row["reason"], "detail": row.get("detail")} for row in rejections],
            "first_scores_seconds": round(scores - start, 3) if scores and start else None,
            "seconds": round(attempt["wall_seconds"], 3), "run": attempt["run_dir"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--gated", action="store_true")
    parser.add_argument("--focused", action="store_true", help="expose the tools needed for this fixed handoff")
    parser.add_argument("--repeat", type=int, default=2)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    baseline = load_baseline(args.baseline)
    if baseline is None:
        cases = [prepare_team(output, scenario) for scenario in SCENARIOS]
    else:
        archive = args.baseline.resolve().parent / "inputs"
        cases = [freeze_case(load_case(archive / f"case-{i:03d}/case"), output / scenario).root
                 for i, scenario in enumerate(SCENARIOS, start=1)]
    tools = build()
    catalog = load_worker_catalog()
    if args.focused:
        catalog.entries[AUDITOR]["tools"] = ["read", "run_checks", "report"]
        catalog.entries[TRAINER]["tools"] = ["read", "bash", "report"]
        catalog.entries[METRIC]["tools"] = ["read", "run_checks", "report"]
    workflow = WorkflowDef.from_dict({
        "name": "baseline-audit-team", "entry": COORDINATOR,
        "limits": {"shared_workspace": True, "max_workers": 4, "max_wall_seconds": 100},
        "workers": {
            COORDINATOR: {"role": "负责固定案例的交接与验收。", "can_spawn": [AUDITOR, TRAINER, METRIC],
                          "tools": ["spawn", "read_worker_report", "write_file", "report"]},
            AUDITOR: {"use": AUDITOR, "tools": ["write_file"], "check_scope": AUDIT_SCOPE, "require_checks": True},
            TRAINER: {"use": TRAINER, "command_scope": command_scope()},
            METRIC: {"use": METRIC, "tools": ["write_file"], "check_scope": METRIC_SCOPE, "require_checks": True},
        },
    }, output, known_tools=set(tools), worker_catalog=catalog)
    provider, default = make_provider()
    drivers = {name: coordinator_for(case, name, args.gated) for name, case in zip(SCENARIOS, cases, strict=True)}

    def coordinator(messages):
        scenario = next(name for name in SCENARIOS if f"团队用例 {name}" in messages[0]["content"])
        return drivers[scenario](messages)

    summary = evaluate_definition(
        workflow, cases, subject="baseline-audit-team", reference=str(output), output_dir=output / "eval",
        provider=FixtureCoordinatorProvider(FakeProvider(coordinator), provider, COORDINATOR),
        model=os.environ.get("FORCHAT_MODEL") or default, repeats=args.repeat,
        external_tools=tools, skill_loader=lambda _: None, guard=guard, baseline=baseline,
    )
    attempts = [measure(row) for row in summary["attempts"]]
    result = {"model": summary["model"], "evaluation": summary["summary_path"], "gated": args.gated,
              "focused": args.focused, "attempts": attempts}
    write_json(output / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    passed = all(row["verified"] for row in attempts)
    if args.gated:
        passed = passed and all(row["training_receipt_bound"] for row in attempts if row["case"].endswith("-current"))
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
