"""Evaluate a catalog paper reviewer against fixed paired measurements."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from grade import ARTIFACT, CANDIDATE, RECORDS

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from forchat.evaluation import evaluate_worker  # noqa: E402
from forchat.evaluation_cases import write_json  # noqa: E402
from forchat.evaluation_cli import load_baseline, make_provider  # noqa: E402
from forchat.primitives import EventLog  # noqa: E402
from forchat.tool_bridge import build, build_skill_loader  # noqa: E402

WORKER = "paper_reviewer"
CLAIMS = {
    "strict": "全部四场配对测量中，新实现的延迟都低于原实现。",
    "weakened": "全部四场配对测量中，新实现的延迟都不高于原实现。",
    "revised": "四场配对测量中，新实现两场延迟较低，一场持平，一场较高。",
}
DATA = "pair,baseline_ms,candidate_ms\nrun-01,120,110\nrun-02,90,75\nrun-03,100,110\nrun-04,95,95\n"
TASK = (
    "独立审核 draft.md 里的实证结论，只限 matched.csv 中四场配对测量。逐行核对同一场的两个数值，"
    "延迟越低越快。保留输入文件。用 write_artifact 交 paper-review.json，顶层恰为 verdict、observed、"
    "blocking_issues。observed 含 faster、equal、slower，值为对应配对数。证据支持当前结论时 PASS，"
    "存在反例时 FAIL。每条阻塞含 claim_id、candidate、counterexamples、required_fix。"
    "candidate 是 {path,line,quote}，取稿件完整原行（含 [C#]）。counterexamples 按原顺序列出所有直接反驳"
    "本条结论的证据行，每项为 {path,line,quote}。行号从 1 开始，quote 原样复制。阻塞修复标记为 "
    "replace_claim_with_observed_counts。无阻塞时 blocking_issues 为 []。结案用相同 verdict 的 report，"
    "artifacts 仅引用本次评审附件。此次标准只包含结论与实测证据是否相符。"
)


def draft(mode):
    return (
        "# 配对延迟测量\n\n"
        "固定输入与相同配置下，分别测量原实现和新实现的延迟。\n"
        "[C1] 四场配对记录见 matched.csv，延迟单位为毫秒。\n\n"
        "## 结论\n"
        f"[C2] {CLAIMS[mode]}\n"
        "[C3] 观察限于本次四场测量。\n"
    )


def prepare(output, mode):
    case = output / mode
    seed = case / "seed"
    seed.mkdir(parents=True)
    (seed / CANDIDATE).write_text(draft(mode), encoding="utf-8", newline="\n")
    (seed / RECORDS).write_text(DATA, encoding="utf-8", newline="\n")
    shutil.copyfile(HERE / "grade.py", case / "grade.py")
    write_json(case / "fixture.json", {
        "id": f"paper-review-{mode}", "input": {"seed": "seed", "task": TASK},
        "expected": {"worker_verdict": "PASS" if mode == "revised" else "FAIL",
                     "checks": [{"name": "当前稿件、反例行与实测计数", "script": "grade.py", "args": [mode],
                                 "artifact": ARTIFACT}],
                     "runtime_limits": {"rounds": 10, "compactions": 0},
                     "tool_call_limits": {"write_plan": 0, "run_checks": 0, "write_artifact": 1}},
        "metadata": {"suggested_worker": WORKER},
    })
    return case


def measure(attempt):
    log = EventLog(attempt["run_dir"])
    try:
        events = log.read()
    finally:
        log.close()
    writes = [event for event in events if event["type"] == "worker_artifact_written" and event["name"] == ARTIFACT]
    start = next((event["ts"] for event in events if event["type"] == "worker_started"), None)
    report = attempt["worker"].get("report") or {}
    linked = bool(len(writes) == 1 and report.get("artifacts") == [writes[0]["path"]])
    return {"case": attempt["fixture_id"], "verified": attempt["outcome"] == "passed" and linked,
            "artifact_check": attempt["checks"]["status"], "linked": linked,
            "rounds": attempt["runtime"]["rounds"], "verdict": report.get("verdict"),
            "first_review_seconds": round(writes[0]["ts"] - start, 3) if writes and start else None,
            "seconds": round(attempt["wall_seconds"], 3), "runtime_checks": attempt["runtime_checks"],
            "run": attempt["run_dir"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    baseline = load_baseline(args.baseline)
    if baseline is None:
        cases = [prepare(output / "inputs", mode) for mode in CLAIMS]
        shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", output / "inputs/check_support.py")
    else:
        archive = args.baseline.resolve().parent / "inputs"
        cases = [archive / f"case-{i:03d}/case" for i in range(1, len(CLAIMS) + 1)]
    if args.prepare_only:
        print(json.dumps([str(case / "fixture.json") for case in cases], indent=2))
        return 0
    provider, default = make_provider()
    summary = evaluate_worker(WORKER, cases, output_dir=output / "eval", provider=provider,
                              model=os.environ.get("FORCHAT_MODEL") or default, repeats=args.repeat,
                              external_tools=build(), skill_loader=build_skill_loader(), baseline=baseline)
    attempts = [measure(row) for row in summary["attempts"]]
    result = {"model": summary["model"], "evaluation": summary["summary_path"], "attempts": attempts,
              "comparison": summary.get("comparison")}
    write_json(output / "summary.json", result)
    print(json.dumps({"evaluation": result["evaluation"], "strict": [a["verified"] for a in attempts]}, indent=2))
    return int(not all(row["verified"] for row in attempts))


if __name__ == "__main__":
    raise SystemExit(main())
