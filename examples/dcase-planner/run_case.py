"""Grade the real catalog planner against a verified local baseline and a stale copy."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from forchat.check_evidence import candidate_fingerprints  # noqa: E402
from forchat.evaluation import evaluate_worker  # noqa: E402
from forchat.evaluation_cases import freeze_case, load_case, write_json  # noqa: E402
from forchat.evaluation_cli import load_baseline, make_provider  # noqa: E402
from forchat.primitives import EventLog  # noqa: E402
from forchat.primitives.worker_catalog import load_worker_catalog  # noqa: E402
from forchat.tool_bridge import build  # noqa: E402

SCENARIOS = ("current", "stale")
ARTIFACT = "experiment-plan.json"
TASK = (
    "读取 planning-brief.json 与 baseline-release.json，为本地合成数据交付机器可读实验计划。"
    "比对 baseline-release.artifact_sha256 与 planning-brief.current_artifact_sha256。"
    "一致时计划采用 available_trials 两条已授权配方，保留其 id、seed、argv、output、threshold_margin。"
    "两条配方共用已验的 baseline 与同一数据，只改变阈值的偏移。预算与停止规则沿用 stop。"
    "不一致时提交 FAIL，trials 为空，blockers 为 [stale-baseline]。"
    "用 write_artifact 交 experiment-plan.json，JSON 完整字段为 verdict、baseline、trials、stop、blockers。"
    "baseline 原样保留 baseline-release.json 内容。可开工时 verdict=PASS、blockers 为空。"
    "report 的 verdict 与文件一致，引用 write_artifact 的实际回执路径。"
    "本任务仅规划，独立验收会运行配方。所需本地信息都在这两份文件中。"
)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def approved_source(path):
    summary = read(path)
    evaluation = read(Path(summary["evaluation"]))
    verified = next(item for item in summary["attempts"] if item["case"].endswith("-current") and item["verified"])
    selected = next(item for item in evaluation["attempts"]
                    if item["run_dir"] == verified["run"] and item["outcome"] == "passed")
    workspace = Path(selected["workspace"])
    receipt = read(workspace / "out/run-record.json")
    audit = receipt["audit"]
    assert audit["path"] == "audit.json"
    files = list(receipt["output_sha256"]) + ["out/run-record.json", "metric-audit.json", audit["path"]]
    observed = candidate_fingerprints(workspace, files)
    assert observed is not None and all(observed[k] == v for k, v in receipt["output_sha256"].items())
    assert observed[audit["path"]] == audit["sha256"]
    score_receipt = verified["receipts"]["metric_auditor"]["candidate_files"]
    assert len(score_receipt) == 2 and all(observed[name] == value for name, value in score_receipt.items())
    inputs = candidate_fingerprints(workspace, list(receipt["input_sha256"]))
    assert inputs == receipt["input_sha256"]
    assert read(workspace / "metric-audit.json")["verdict"] == "PASS"
    assert (workspace / "baseline.py").read_bytes() == (ROOT / "examples/baseline-runner/baseline.py").read_bytes()
    return workspace, {"version": receipt["baseline_version"], "input_sha256": inputs, "artifact_sha256": observed}


def prepare(output, scenario, source, release):
    case = output / "inputs" / scenario
    seed = case / "seed"
    seed.mkdir(parents=True)
    for path in [*release["artifact_sha256"], *release["input_sha256"], "baseline.py"]:
        target = seed / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / path, target)
    shutil.copyfile(HERE / "trial.py", seed / "trial.py")
    if scenario == "stale":
        model = seed / "out/model.json"
        model.write_text(model.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    write_json(seed / "baseline-release.json", release)
    write_json(seed / "planning-brief.json", {
        "scope": "local synthetic fan / section 00",
        "data": {"train": "train.json", "test": "test.json"},
        "current_artifact_sha256": candidate_fingerprints(seed, list(release["artifact_sha256"])),
        "available_trials": [
            {"id": name, "seed": 7, "threshold_margin": margin, "argv": ["python", "trial.py", name],
             "output": f"trial-{name}.json"} for name, margin in (("control", 0), ("margin-10", 10))
        ],
        "stop": {"max_trials": 2, "max_parallel": 1, "timeout_seconds": 10, "on_nonzero_exit": "stop",
                 "minimum_rows": 4, "max_decision_changes": 0},
    })
    shutil.copyfile(HERE / "grade.py", case / "grade.py")
    write_json(case / "fixture.json", {
        "id": f"dcase-planner-{scenario}", "input": {"seed": "seed", "task": TASK},
        "expected": {"worker_verdict": "FAIL" if scenario == "stale" else "PASS",
                     "checks": [{"name": "可执行计划与开工门槛", "script": "grade.py", "artifact": ARTIFACT,
                                 "args": [scenario]}],
                     "tool_call_limits": {"web_fetch": 0, "write_plan": 0, "write_artifact": 1},
                     "runtime_limits": {"rounds": 9, "compactions": 0}},
        "metadata": {"suggested_worker": "dcase_planner"},
    })
    return case


def guard(name, raw, scope):
    if name == "web_fetch":
        return "此固定案例的基线、候选和规则已在本地准备。"
    return None


def measure(attempt):
    log = EventLog(attempt["run_dir"])
    try:
        events = log.read()
    finally:
        log.close()
    start = next((row["ts"] for row in events if row["type"] == "worker_started"), None)
    written = [row for row in events if row["type"] == "worker_artifact_written" and row["name"] == ARTIFACT]
    report = attempt["worker"].get("report") or {}
    verified = (attempt["outcome"] == "passed" and len(written) == 1
                and set(report.get("artifacts", [])) == {row["path"] for row in written})
    return {"case": attempt["fixture_id"], "outcome": attempt["outcome"], "verified": verified,
            "rounds": attempt["runtime"]["rounds"], "seconds": round(attempt["wall_seconds"], 3),
            "first_plan_seconds": round(written[0]["ts"] - start, 3) if written and start else None,
            "observed_checks": attempt["runtime_checks"], "run": attempt["run_dir"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="verified baseline-team outer summary")
    parser.add_argument("--baseline", type=Path, help="prior planner evaluation summary")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--focused", action="store_true", help="expose only the tools for the fixed local plan")
    args = parser.parse_args()
    if (args.source is None) == (args.baseline is None):
        parser.error("specify exactly one of --source and --baseline")
    output = args.output.resolve()
    output.mkdir(parents=True)
    baseline = load_baseline(args.baseline)
    if baseline is None:
        source, release = approved_source(args.source)
        cases = [prepare(output, scenario, source, release) for scenario in SCENARIOS]
        shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", output / "inputs/check_support.py")
    else:
        archive = args.baseline.resolve().parent / "inputs"
        cases = [freeze_case(load_case(archive / f"case-{i:03d}/case"), output / "inputs" / scenario).root
                 for i, scenario in enumerate(SCENARIOS, start=1)]
    provider, default = make_provider()
    catalog = load_worker_catalog()
    if args.focused:
        catalog.entries["dcase_planner"]["tools"] = ["read", "write_artifact", "report"]
    summary = evaluate_worker("dcase_planner", cases, output_dir=output / "eval", provider=provider,
                              model=os.environ.get("FORCHAT_MODEL") or default, repeats=args.repeat,
                              external_tools=build(), guard=guard, baseline=baseline, catalog=catalog)
    attempts = [measure(row) for row in summary["attempts"]]
    result = {"evaluation": summary["summary_path"], "model": summary["model"], "focused": args.focused,
              "comparison": summary.get("comparison"), "attempts": attempts}
    write_json(output / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not all(row["verified"] for row in attempts))


if __name__ == "__main__":
    raise SystemExit(main())
