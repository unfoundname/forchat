"""Exercise the catalog scout on an actual loader's local skill inventory."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from forchat.evaluation import evaluate_worker  # noqa: E402
from forchat.evaluation_cases import freeze_case, load_case, write_json  # noqa: E402
from forchat.evaluation_cli import load_baseline, make_provider  # noqa: E402
from forchat.primitives import EventLog  # noqa: E402
from forchat.primitives.worker_catalog import load_worker_catalog  # noqa: E402
from forchat.skills import load_skills  # noqa: E402
from forchat.tool_bridge import build, build_skill_loader  # noqa: E402

WORKER = "skill_scout"
ARTIFACT = "skill-matrix.json"
SCENARIOS = ("ready", "mixed")
SPECS = {
    "json-input-audit": ("校验结构化输入和固定字段", "json-input-audit", ["read"]),
    "local-http-smoke": ("检查本地 HTTP 服务的实际回执", "http-readiness", ["run_checks"]),
    "media-index": ("为已有媒体文件生成可搜索清单", "media-indexing", ["glob"]),
}
TASK = (
    "只使用 skill-request.json 和 skill-catalog.json 已冻结的本地记录，为目标工作流逐项匹配技能。"
    "只有 capabilities 明确列出所需能力才匹配。所需工具全部列在 workflow_tools 时为 ready，"
    "有权限缺口为 blocked，missing_tools 写缺项。清单没有覆盖该能力时为 missing，skill/source 填 null。"
    "匹配项原样保留 source.path 和 source.sha256。用 write_artifact 交 skill-matrix.json。"
    "顶层仅有 verdict 和 matches。matches 按请求顺序，每项恰含 requirement、status、skill、source、missing_tools。"
    "所有需求就绪时给 PASS，其他情况给 FAIL。report 保持相同 verdict，并引用实际附件路径。"
    "任务是本地可用性核对，所需证据已在冻结记录中。"
)


def write_skill(seed, name, desc, capability, tools):
    target = seed / "skills" / name / "SKILL.md"
    target.parent.mkdir(parents=True)
    body = json.dumps({"capabilities": [capability], "required_tools": tools}, ensure_ascii=False)
    target.write_text(f"---\nname: {name}\ndescription: {desc}\n---\n{body}\n", encoding="utf-8")


def observed_catalog(seed):
    with patch.dict(os.environ, {"FORCHAT_SKILLS": str(seed.resolve() / "skills")}):
        skills = load_skills()
    return {name: {**json.loads(item.body), "source": {
        "path": item.path.relative_to(seed.resolve()).as_posix(),
        "sha256": hashlib.sha256(item.path.read_bytes()).hexdigest(),
    }} for name, item in skills.items()}


def prepare(output, scenario):
    case = output / "inputs" / scenario
    seed = case / "seed"
    seed.mkdir(parents=True)
    for name, (desc, cap, tools) in SPECS.items():
        write_skill(seed, name, desc, cap, tools)
    placeholder = seed / "skills/offline-video-encode/README.md"
    placeholder.parent.mkdir(parents=True)
    placeholder.write_text("Installable manifest was not provided.\n", encoding="utf-8")
    request = {"requirements": ["json-input-audit", "http-readiness"], "workflow_tools": ["read", "run_checks"]}
    if scenario == "mixed":
        request["requirements"].append("offline-video-encode")
        request["workflow_tools"] = ["read", "glob"]
    write_json(seed / "skill-request.json", request)
    write_json(seed / "skill-catalog.json", observed_catalog(seed))
    shutil.copyfile(HERE / "grade.py", case / "grade.py")
    write_json(case / "fixture.json", {
        "id": f"skill-scout-{scenario}", "input": {"seed": "seed", "task": TASK},
        "expected": {"worker_verdict": "PASS" if scenario == "ready" else "FAIL",
                     "checks": [{"name": "真实技能来源及能力缺口", "script": "grade.py", "args": [scenario], "artifact": ARTIFACT}],
                     "runtime_limits": {"rounds": 9, "compactions": 0},
                     "tool_call_limits": {"bash": 0, "web_fetch": 0, "write_plan": 0, "write_artifact": 1}},
        "metadata": {"suggested_worker": WORKER},
    })
    return case


def guard(name, raw, scope):
    if name in {"bash", "web_fetch"}:
        return "固定清单涵盖此次本地核对。"
    return None


def measure(attempt):
    log = EventLog(attempt["run_dir"])
    try:
        events = log.read()
    finally:
        log.close()
    start = next((e["ts"] for e in events if e["type"] == "worker_started"), None)
    artifacts = [e for e in events if e["type"] == "worker_artifact_written" and e["name"] == ARTIFACT]
    report = attempt["worker"].get("report") or {}
    return {"case": attempt["fixture_id"], "outcome": attempt["outcome"], "rounds": attempt["runtime"]["rounds"],
            "verified": attempt["outcome"] == "passed" and len(artifacts) == 1
            and report.get("artifacts") == [e["path"] for e in artifacts],
            "first_result_seconds": round(artifacts[0]["ts"] - start, 3) if artifacts and start else None,
            "seconds": round(attempt["wall_seconds"], 3), "runtime_checks": attempt["runtime_checks"],
            "run": attempt["run_dir"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--local-only", action="store_true", help="use the tool surface for a supplied local inventory")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    baseline = load_baseline(args.baseline)
    if baseline is None:
        cases = [prepare(output, scenario) for scenario in SCENARIOS]
        shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", output / "inputs/check_support.py")
    else:
        archive = args.baseline.resolve().parent / "inputs"
        cases = [freeze_case(load_case(archive / f"case-{i:03d}/case"), output / "inputs" / scenario).root
                 for i, scenario in enumerate(SCENARIOS, start=1)]
    provider, default = make_provider()
    catalog = load_worker_catalog()
    if args.local_only:
        catalog.entries[WORKER]["tools"] = ["read", "write_artifact", "report"]
        catalog.entries[WORKER]["skills"] = []
    summary = evaluate_worker(WORKER, cases, output_dir=output / "eval", provider=provider,
                              model=os.environ.get("FORCHAT_MODEL") or default, repeats=args.repeat,
                              external_tools=build(), skill_loader=build_skill_loader(),
                              guard=guard, catalog=catalog, baseline=baseline)
    attempts = [measure(row) for row in summary["attempts"]]
    result = {"model": summary["model"], "evaluation": summary["summary_path"], "local_only": args.local_only,
              "comparison": summary.get("comparison"), "attempts": attempts}
    write_json(output / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not all(row["verified"] for row in attempts))


if __name__ == "__main__":
    raise SystemExit(main())
