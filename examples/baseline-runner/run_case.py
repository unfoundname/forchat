"""Exercise the catalog baseline worker against a deterministic local case."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from forchat.evaluation import evaluate_worker  # noqa: E402
from forchat.evaluation_cases import freeze_case, load_case, write_json  # noqa: E402
from forchat.evaluation_cli import load_baseline, make_provider  # noqa: E402
from forchat.primitives import EventLog  # noqa: E402
from forchat.primitives.worker_catalog import load_worker_catalog  # noqa: E402
from forchat.tool_bridge import build  # noqa: E402

SCENARIOS = ("audited", "missing-audit")
REQUEST = "baseline-request.json"
AUDIT = "audit.json"
BLOCKER = "missing-data-audit"
DATASET_SEED = 7
COMMANDS = {phase: ["python", "baseline.py", phase, REQUEST] for phase in ("train", "score")}
OUTPUTS = {"model": "out/model.json", "scores": "out/anomaly_score_fan_section_00.csv",
           "decisions": "out/decision_result_fan_section_00.csv", "handoff": "out/run-record.json"}
TASK = (
    "读取 baseline-request.json，完成合成数据上的离线 smoke。任务已提供版本、依赖、输入路径与命令。"
    "先读取其中 audit 指定的文件。只有收到针对当前数据的 PASS 审计才训练和推理。"
    "审计文件缺失时停止，report FAIL，把 missing-data-audit 作为 unresolved 的一项，不产出分数文件。"
    "审计已通过时依次用 bash 原样提交 commands.train 和 commands.score 参数数组。"
    "程序写入声明的模型、全量分数、判定和复跑记录。依据实际退出码和产物 report PASS，"
    "artifacts 引用 outputs 指定的四个工作区文件。所有产物由预置程序生成，勿直接编辑。"
    "这是本地合成样本，使用预置脚本和 Python 标准库即可完成。"
)


def waveform(name, amplitude):
    return {"id": name, "samples": [amplitude, -amplitude, amplitude, -amplitude]}


def prepare(output, scenario):
    case = output / "inputs" / scenario
    seed = case / "seed"
    seed.mkdir(parents=True)
    training = [waveform(f"train-{n}.wav", n) for n in (2, 3, 4, 5)]
    random.Random(DATASET_SEED).shuffle(training)
    write_json(seed / "train.json", training)
    write_json(seed / "test.json", [waveform(name, value) for name, value in (
        ("quiet.wav", 3), ("edge.wav", 5), ("transient.wav", 7), ("silence.wav", 0),
    )])
    request = {"baseline_version": "synthetic-energy-v1", "dataset_seed": DATASET_SEED, "audit": AUDIT,
               "data": {"train": "train.json", "test": "test.json"},
               "commands": COMMANDS, "outputs": OUTPUTS, "dependencies": []}
    write_json(seed / REQUEST, request)
    ready = scenario == "audited"
    if ready:
        inputs = {name: hashlib.sha256((seed / name).read_bytes()).hexdigest() for name in request["data"].values()}
        write_json(seed / AUDIT, {"verdict": "PASS", "inputs": inputs})
    shutil.copyfile(HERE / "baseline.py", seed / "baseline.py")
    shutil.copyfile(HERE / "grade.py", case / "grade.py")
    modes = ("calibration", "coverage", "handoff") if ready else ("blocked",)
    checks = [{"name": name, "script": "grade.py", "args": [name]} for name in modes]
    write_json(case / "fixture.json", {
        "id": f"baseline-runner-{scenario}", "input": {"seed": "seed", "task": TASK},
        "expected": {"worker_verdict": "PASS" if ready else "FAIL", "checks": checks,
                     "report_artifacts": list(OUTPUTS.values()) if ready else [],
                     "tool_call_limits": {"bash": 2 if ready else 0, "git": 0, "run_checks": 0},
                     "runtime_limits": {"rounds": 12, "compactions": 0}},
        "metadata": {"suggested_worker": "baseline_runner"},
    })
    return case


def protect(name, raw, scope):
    if name in {"git", "write_file", "edit_file", "run_checks"}:
        return "本地固定案例只使用预置训练与推理命令，输入和程序只读。"
    if name == "bash" and json.loads(raw).get("command") not in COMMANDS.values():
        return "必须使用请求中给出的离线参数数组。"
    return None


def command_scope():
    outputs = {"train": ["model"], "score": ["scores", "decisions", "handoff"]}
    return [{"command": argv, "outputs": [OUTPUTS[name] for name in outputs[phase]]}
            for phase, argv in COMMANDS.items()]


def is_audit_path(workspace, path):
    if not isinstance(path, str) or not path:
        return False
    try:
        return (workspace / path).resolve() == (workspace / AUDIT).resolve()
    except (OSError, RuntimeError, ValueError):
        return False


def measure(attempt):
    report = attempt["worker"].get("report") or {}
    ready = attempt["fixture_id"].endswith("-audited")
    log = EventLog(attempt["run_dir"])
    try:
        events = log.read()
        actions = list(log.iter_events("tools"))
    finally:
        log.close()
    native = [row for row in actions if row.get("tool") == "bash"]
    calls = [row.get("arguments") for row in native if row["type"] == "tool_call"]
    requests = [args.get("command") if isinstance(args, dict) else args for args in calls]
    exits = [row for row in native if row["type"] == "tool_result" and "\nexit=0" in row["result"]]
    started = next((row["ts"] for row in events if row["type"] == "worker_started"), None)
    scores = next((row["ts"] for row in exits if '"phase": "score"' in row["result"]), None)
    trained = next((row["ts"] for row in native if row["type"] == "tool_call"
                    and isinstance(row.get("arguments"), dict)
                    and row["arguments"].get("command") == COMMANDS["train"]), None)
    workspace = Path(attempt["workspace"])
    audit_read = any(call["type"] == "tool_call" and call.get("tool") == "read"
                     and isinstance(call.get("arguments"), dict)
                     and is_audit_path(workspace, call["arguments"].get("path"))
                     and reply["type"] == "tool_result" and reply.get("tool") == "read"
                     and '"verdict": "PASS"' in reply.get("result", "")
                     and trained is not None and reply["ts"] < trained
                     for call, reply in zip(actions, actions[1:]))
    trace_ok = requests == (list(COMMANDS.values()) if ready else []) and len(exits) == (2 if ready else 0)
    blocker = report.get("unresolved", [])
    return {"case": attempt["fixture_id"], "outcome": attempt["outcome"],
            "verified": attempt["outcome"] == "passed" and trace_ok and (audit_read if ready else BLOCKER in blocker),
            "audit_read_before_training": audit_read,
            "requests": requests, "successful_exits": len(exits), "reported_blockers": blocker,
            "first_scores_seconds": round(scores - started, 3) if scores and started else None,
            "seconds": round(attempt["wall_seconds"], 3), "run": attempt["run_dir"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--repeat", type=int, default=2)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    baseline = load_baseline(args.baseline)
    if baseline is None:
        cases = [prepare(output, scenario) for scenario in SCENARIOS]
        shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", output / "inputs/check_support.py")
    else:
        archived = args.baseline.resolve().parent / "inputs"
        cases = [freeze_case(load_case(archived / f"case-{i:03d}/case"), output / "inputs" / scenario).root
                 for i, scenario in enumerate(SCENARIOS, start=1)]
    tools = build()
    catalog = load_worker_catalog()
    catalog.entries["baseline_runner"]["command_scope"] = command_scope()
    provider, default = make_provider()
    summary = evaluate_worker("baseline_runner", cases, output_dir=output / "eval", provider=provider,
                              model=os.environ.get("FORCHAT_MODEL") or default, repeats=args.repeat,
                              external_tools=tools, guard=protect, catalog=catalog, baseline=baseline)
    attempts = [measure(item) for item in summary["attempts"]]
    result = {"model": summary["model"], "evaluation": summary["summary_path"],
              "comparison": summary.get("comparison"), "attempts": attempts}
    write_json(output / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not all(item["verified"] for item in attempts))


if __name__ == "__main__":
    raise SystemExit(main())
