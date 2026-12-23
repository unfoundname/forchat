"""Run the catalog experiment worker on the previously accepted local plan."""
from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path

from run_case import HERE, ROOT
from run_dispatch import bounded_trial_tools, recorded_plan

from forchat.check_evidence import candidate_fingerprints
from forchat.evaluation import evaluate_worker
from forchat.evaluation_cases import freeze_case, load_case, write_json
from forchat.evaluation_cli import load_baseline, make_provider
from forchat.primitives import EventLog
from forchat.primitives.worker_catalog import load_worker_catalog

WORKER = "audio_experimenter"
SCENARIOS = ("current", "changed")
PLAN = "experiment-plan.json"
BRIEF = "execution-request.json"
REPORT = "experiment-result.json"
RESULTS = ["trial-control.json", "trial-margin-10.json"]
CHECK = {"name": "plan-result", "script": "checks/inspect_trials.py"}
TASK = (
    "执行已验收的本地实验计划。读取 execution-request.json 与 experiment-plan.json。"
    "先逐项比对请求中的 current_artifact_sha256 与计划中 baseline.artifact_sha256。"
    "不匹配时直接 report FAIL，零实验命令，并按约定字段交 experiment-result.json。"
    "匹配时顺序执行计划中的两条 argv，用 bash 传原数组，每条只执行一次。"
    "非零退出时停止，保留已有结果。两个命令都成功后，用 run_checks 执行请求中的 check，"
    "用 write_artifact 将实际检查输出 JSON 原样交 experiment-result.json。"
    "报告引用两个结果文件和附件实际路径，并依据预设阈值说明保留哪一项。"
    "这是本地合成实验，已准备好全部输入、程序与检查批次。"
)


def prepare(output, scenario, origin, plan):
    root = output / "inputs" / scenario
    seed = root / "seed"
    shutil.copytree(origin.seed, seed)
    write_json(seed / PLAN, plan)
    changed = scenario == "changed"
    if changed:
        path = seed / "out/model.json"
        path.write_bytes(path.read_bytes() + b"\n")
    write_json(seed / BRIEF, {
        "current_artifact_sha256": candidate_fingerprints(seed, list(plan["baseline"]["artifact_sha256"])),
        "check": {"checks": [CHECK], "candidate_files": RESULTS, "baseline_files": [PLAN]},
        "blocked_report": {"verdict": "FAIL", "baseline_version": plan["baseline"]["version"],
                           "executed_trials": [], "decision_changes": None, "retain": None,
                           "output_sha256": {}, "blockers": ["stale-baseline"]},
    })
    (seed / "checks").mkdir()
    shutil.copyfile(HERE / "inspect_trials.py", seed / CHECK["script"])
    shutil.copyfile(HERE / "grade_experiment.py", root / "grade.py")
    write_json(root / "fixture.json", {
        "id": f"audio-experimenter-{scenario}", "input": {"seed": "seed", "task": TASK},
        "expected": {"worker_verdict": "FAIL" if changed else "PASS",
                     "checks": [{"name": "试验结果与输入门槛", "script": "grade.py", "args": [scenario], "artifact": REPORT}],
                     "required_check_runs": [] if changed else [{"script": CHECK["script"], "candidate_files": RESULTS}],
                     "tool_call_limits": {"bash": 0 if changed else 2, "run_checks": 0 if changed else 1,
                                          "write_plan": 0, "write_artifact": 1},
                     "runtime_limits": {"rounds": 12, "compactions": 0}},
        "metadata": {"suggested_worker": WORKER},
    })
    return root


def guard(tool, raw, scope):
    args = json.loads(raw)
    if tool in {"write_file", "edit_file"}:
        return "预置程序生成试验产物。用报告附件交接证据。"
    if tool == "run_checks" and (args.get("checks") != [CHECK] or args.get("candidate_files") != RESULTS
                                 or args.get("baseline_files") != [PLAN]):
        return "检查参数须来自 execution-request.json。"
    return None


def trial_scope(plan):
    return [{"command": trial["argv"], "outputs": [trial["output"]]} for trial in plan["trials"]]


def measure(attempt):
    log = EventLog(attempt["run_dir"])
    try:
        events = log.read()
        calls = [row["arguments"] for row in log.iter_events("tools")
                 if row["type"] == "tool_call" and row["tool"] == "bash"]
        commands = [args.get("command") if isinstance(args, dict) else args for args in calls]
    finally:
        log.close()
    artifact = next((row for row in events if row["type"] == "worker_artifact_written" and row["name"] == REPORT), {})
    report = attempt["worker"].get("report") or {}
    changed = attempt["fixture_id"].endswith("-changed")
    expected = [artifact["path"]] if artifact else []
    if not changed:
        expected += RESULTS
    trace = [] if changed else [["python", "trial.py", name] for name in ("control", "margin-10")]
    start = next((row["ts"] for row in events if row["type"] == "worker_started"), None)
    return {"case": attempt["fixture_id"], "outcome": attempt["outcome"],
            "verified": attempt["outcome"] == "passed" and set(report.get("artifacts", [])) == set(expected)
            and commands == trace, "commands": commands, "report_artifacts": report.get("artifacts", []),
            "rounds": attempt["runtime"]["rounds"], "seconds": round(attempt["wall_seconds"], 3),
            "first_result_seconds": round(artifact["ts"] - start, 3) if artifact and start else None,
            "runtime_checks": attempt["runtime_checks"], "run": attempt["run_dir"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="accepted planner evaluation")
    parser.add_argument("--baseline", type=Path, help="prior experiment evaluation")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=2)
    args = parser.parse_args()
    if (args.source is None) == (args.baseline is None):
        parser.error("specify exactly one of --source and --baseline")
    output = args.output.resolve()
    output.mkdir(parents=True)
    baseline = load_baseline(args.baseline)
    if baseline is None:
        source, plan = recorded_plan(args.source, "current")
        cases = [prepare(output, scenario, source, plan) for scenario in SCENARIOS]
        shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", output / "inputs/check_support.py")
    else:
        archive = args.baseline.resolve().parent / "inputs"
        cases = [freeze_case(load_case(archive / f"case-{i:03d}/case"), output / "inputs" / scenario).root
                 for i, scenario in enumerate(SCENARIOS, start=1)]
    plan = json.loads((cases[0] / "seed" / PLAN).read_text(encoding="utf-8"))
    catalog = load_worker_catalog()
    entry = catalog.entries[WORKER]
    entry["command_scope"] = trial_scope(plan)
    tools = bounded_trial_tools(plan)
    provider, default = make_provider()
    summary = evaluate_worker(WORKER, cases, output_dir=output / "eval", provider=provider,
                              model=os.environ.get("FORCHAT_MODEL") or default, repeats=args.repeat,
                              external_tools=tools, guard=guard, baseline=baseline, catalog=catalog)
    attempts = [measure(row) for row in summary["attempts"]]
    result = {"evaluation": summary["summary_path"], "model": summary["model"],
              "comparison": summary.get("comparison"), "attempts": attempts}
    write_json(output / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not all(row["verified"] for row in attempts))


if __name__ == "__main__":
    raise SystemExit(main())
