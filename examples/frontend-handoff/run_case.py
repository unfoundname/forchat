"""Pass a frozen design artifact to the real frontend template and measure delivery."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from forchat.check_evidence import file_fingerprints  # noqa: E402
from forchat.evaluation import evaluate_worker  # noqa: E402
from forchat.evaluation_artifacts import verified_artifacts  # noqa: E402
from forchat.evaluation_cli import load_baseline, make_provider  # noqa: E402
from forchat.primitives.store import EventLog  # noqa: E402
from forchat.ui_assets import WORKBENCH  # noqa: E402

DESIGN = "design-handoff.json"
CHECK_SCOPE = {
    "checks": [{"script": "checks/accept.py"}],
    "baseline_files": [DESIGN],
    "candidate_files": ["App.jsx", "styles.css"],
}
CANDIDATE = set(CHECK_SCOPE["candidate_files"])


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def design_input(report):
    if report is None:
        return (HERE / "design-handoff.json").read_bytes()
    attempt = next((a for a in load(report)["attempts"] if a["outcome"] == "passed"), None)
    if attempt is None or attempt["checks"]["status"] != "pass":
        raise ValueError("upstream handoff has no independent acceptance")
    root = Path(attempt["run_dir"]).resolve()
    log = EventLog(root)
    try:
        events = log.read()
    finally:
        log.close()
    worker = attempt["worker"]
    delivery = worker.get("delivery")
    if delivery is None:
        # Older summaries preceded the persisted delivery field.
        finished = {event.get("delivery", 1) for event in events
                    if event["type"] == "worker_done" and event["worker_id"] == worker["id"]}
        if len(finished) > 1:
            raise ValueError("accepted upstream delivery is ambiguous")
        delivery = next(iter(finished), 1)
    artifact = verified_artifacts(root, events, worker_id=worker["id"], delivery=delivery, names={DESIGN}).get(DESIGN)
    if artifact is None:
        raise ValueError("upstream delivery has no verified design artifact")
    return artifact.read_bytes()


def prepare(output, renderer, content):
    renderer = renderer.resolve()
    versions = {name: load(renderer / "node_modules" / name / "package.json")["version"]
                for name in ("react", "react-dom", "vite")}
    folder = output / "case"
    shutil.copytree(HERE / "fixture", folder, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (folder / "seed/design-handoff.json").write_bytes(content)
    toolchain = {"renderer": str(renderer), "versions": versions,
                 "lock_sha256": hashlib.sha256((renderer / "package-lock.json").read_bytes()).hexdigest()}
    (folder / "seed/toolchain.json").write_text(json.dumps(toolchain), encoding="utf-8")
    return folder


def guard(name, raw, scope):
    args = json.loads(raw)
    if name in {"write_file", "edit_file"} and args.get("path") not in CANDIDATE:
        return "本案例只允许修改 App.jsx 和 styles.css。"
    if name == "bash" and args.get("command") != ["npm", "run", "build"]:
        return "本案例的编译和浏览器服务由 checks/accept.py 管理。可直接用 run_checks。"
    if name == "run_checks":
        checks = args.get("checks")
        files = args.get("candidate_files")
        if (not isinstance(checks, list) or len(checks) != 1 or not isinstance(checks[0], dict)
                or checks[0].get("script") != CHECK_SCOPE["checks"][0]["script"]
                or checks[0].get("args") or checks[0].get("cwd")
                or args.get("baseline_files") != CHECK_SCOPE["baseline_files"]
                or files not in (["App.jsx", "styles.css"], ["styles.css", "App.jsx"])):
            return "本案例的 run_checks 参数见固定任务，须同时绑定设计基准与两个候选文件。"
    if name.startswith("page_") or name == "layout_diff":
        return "本案例的浏览器由 checks/accept.py 管理。可直接用 run_checks。"
    return None


def candidate_check_times(tools, workspace):
    paths = file_fingerprints(workspace, sorted(CANDIDATE))
    accepted = []
    for e in tools:
        if e["type"] != "tool_result" or e["tool"] != "run_checks":
            continue
        result = e.get("result", "")
        if not result.startswith("验收总结果：PASS"):
            continue
        for line in result.splitlines():
            if line.startswith("@@CHECK_EVIDENCE "):
                receipt = json.loads(line.split(" ", 1)[1])
                if paths and receipt.get("candidate_files") == paths:
                    accepted.append(e["ts"])
    return accepted


def delivery(attempt):
    log = EventLog(attempt["run_dir"])
    try:
        events = [e for e in log.read() if e.get("worker_id") == attempt["worker"]["id"]]
        tools = [e for e in log.iter_events("tools") if e.get("worker_id") == attempt["worker"]["id"]]
    finally:
        log.close()
    start = next((e["ts"] for e in events if e["type"] == "worker_started"), None)
    accepted = candidate_check_times(tools, Path(attempt["workspace"]))
    return {
        "outcome": attempt["outcome"],
        "rounds": attempt["runtime"]["rounds"],
        "compactions": attempt["runtime"]["compactions"],
        "wall_seconds": round(attempt["wall_seconds"], 3),
        "first_checked_candidate_seconds": round(min(accepted) - start, 3) if accepted and start is not None else None,
        "bash_calls": sum(e["type"] == "tool_call" and e["tool"] == "bash" for e in tools),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--design-report", type=Path)
    parser.add_argument("--renderer", type=Path, default=WORKBENCH)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    content = design_input(args.design_report)
    folder = prepare(args.output, args.renderer, content)
    if args.prepare_only:
        print(folder.resolve())
        return 0
    provider, default_model = make_provider()
    summary = evaluate_worker("frontend", [folder], output_dir=args.output / "eval", provider=provider,
                              model=os.environ.get("FORCHAT_MODEL") or default_model, guard=guard,
                              repeats=args.repeat, baseline=load_baseline(args.baseline))
    evidence = {"source": str(args.design_report) if args.design_report else "checked-in design",
                "design_sha256": hashlib.sha256(content).hexdigest(),
                "model": summary["model"], "summary": summary["summary_path"],
                "comparison": summary.get("comparison"),
                "attempts": [delivery(a) for a in summary["attempts"] if a.get("worker", {}).get("id")]}
    (args.output / "summary.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False))
    return int(summary["passed"] != summary["total"])


if __name__ == "__main__":
    raise SystemExit(main())
