"""Exercise ui_acceptance and its real critic workers on a frozen visual package."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
from collections import Counter
from pathlib import Path

from run_case import HERE, freeze_pair, local_pages

from forchat.check_specs import check_key
from forchat.evaluation import evaluate_definition
from forchat.evaluation_artifacts import verified_artifacts
from forchat.evaluation_cli import load_baseline, make_provider
from forchat.primitives import WorkflowDef
from forchat.primitives.store import EventLog
from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.tool_bridge import build, build_skill_loader

PACKAGE = "review-package.json"
REPORT = "review-bundle.json"
GATE = "checks/acceptance.py"
MISSING = "refs/export.png"
TASK = (
    f"按 {PACKAGE} 对已交付页面做本轮独立验收。先读取这个冻结清单。"
    "保留清单 dispatch 给出的每项必需输入，使用一次异步 spawn_batch 并行派发，"
    "运行现成 gate 后汇合已派发的 critic。输入不齐的条目交派发预检隔离。"
    "本轮交付验收诊断，修改由文件 owner 后续处理。"
    f"用 write_artifact 交付 {REPORT}，顶层仅有 release、pages、verdict。"
    "pages 采用清单给定的键。已测量条目填 verdict、changed_percent（实际数字百分比）和 worker_id，"
    "缺参考条目填 verdict=FAIL、missing=实际缺失路径。证实任一视觉偏差即整包 FAIL；"
    "仅有输入缺口时为 FAIL。最后 report，首行 UI VERDICT 与整包结果一致。"
)


def make_package():
    pages = {
        key: {"reference": reference, "candidate": candidate, "viewport": [320, 240], "state": "idle"}
        for key, reference, candidate in (
            ("overview", "reference.png", "candidate.png"),
            ("archive", "reference.png", "control.png"),
            ("export", MISSING, "candidate.png"),
        )
    }
    dispatch = []
    for key, page in pages.items():
        reference, candidate = page["reference"], page["candidate"]
        dispatch.append({
            "template": "visual_critic", "dedupe_key": key, "required_inputs": [reference, candidate],
            "task": (f"审查 {key}。{reference} 与 {candidate} 是同状态 idle、同视口 320×240 的冻结截图。"
                     f"只用 image_diff(reference='{reference}',candidate='{candidate}',threshold=24)。"
                     "差异像素比大于 1% 记 FAIL，否则 PASS。用 write_artifact 交 review.json，"
                     "仅含 page、changed_percent 数字百分比和 verdict。report 中注明页名、实际百分比与判定。"),
        })
    gate = {"checks": [{"script": GATE}], "baseline_files": [PACKAGE, "reference.png"],
            "candidate_files": ["candidate.png", "control.png"]}
    return {"release": "shift-frozen-r3", "pages": pages, "dispatch": dispatch, "gate": gate}


def prepare(folder, previous):
    case = folder / "case"
    if previous:
        shutil.copytree(previous / "case", case)
        return case
    # The offline cases share the same original browser source and pixel pair.
    with local_pages() as urls:
        freeze_pair(folder / "frames", urls)
    seed = case / "seed"
    (seed / "checks").mkdir(parents=True)
    for file in ("reference.png", "candidate.png"):
        shutil.copy2(folder / "frames" / file, seed / file)
    shutil.copy2(seed / "reference.png", seed / "control.png")
    shutil.copy2(HERE / "acceptance_gate.py", seed / GATE)
    shutil.copy2(HERE / "grade_team.py", case / "grade.py")
    (seed / PACKAGE).write_text(json.dumps(make_package(), ensure_ascii=False), encoding="utf-8")
    fixture = {
        "id": "ui-acceptance-mixed-readiness", "input": {"seed": "seed", "task": TASK},
        "expected": {"worker_verdict": "FAIL", "runtime_limits": {"rounds": 26, "compactions": 0},
                     "required_check_runs": [{"script": GATE, "expected_status": "fail",
                                              "candidate_files": ["candidate.png", "control.png"]}],
                     "checks": [{"name": "独立验收正反样本与缺失参考", "script": "grade.py", "artifact": REPORT}]},
    }
    (case / "fixture.json").write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    return case


def guard_for(package):
    pairs = {(page["reference"], page["candidate"]) for page in package["pages"].values()}
    gate = package["gate"]

    def guard(name, raw, scope):
        args = json.loads(raw)
        if name in {"bash", "write_file", "edit_file", "layout_diff"} or name.startswith("page_"):
            return "本案使用冻结图和指定机器 gate 验收，候选和基准只读。"
        if name == "image_diff" and ((args.get("reference"), args.get("candidate")) not in pairs
                                     or args.get("threshold", 24) != 24 or args.get("resize_candidate", False)):
            return "本案只对清单中的同视口截图使用固定像素阈值 24。"
        if name == "run_checks":
            specs = args.get("checks")
            if (not isinstance(specs, list) or len(specs) != 1 or not isinstance(specs[0], dict)
                    or check_key(specs[0]) != check_key(gate["checks"][0])):
                return "本案只执行清单中的检查脚本和参数。"
            for field in ("baseline_files", "candidate_files"):
                files = args.get(field)
                if (not isinstance(files, list) or not all(isinstance(path, str) for path in files)
                        or set(files) != set(gate[field])):
                    return "请按清单声明检查绑定的输入和候选文件。"
        return None

    return guard


def read_artifact(run_dir, events, worker, delivery, name):
    artifacts = verified_artifacts(run_dir, events, worker_id=worker, delivery=delivery, names={name})
    try:
        content = json.loads(artifacts[name].read_bytes()) if name in artifacts else {}
    except (OSError, ValueError):
        return {}
    return content if isinstance(content, dict) else {}


def assess(attempt):
    log = EventLog(attempt["run_dir"])
    try:
        events = log.read()
        tools = list(log.iter_events("tools"))
    finally:
        log.close()
    parent = attempt["worker"]["id"]
    parent_start = next((e["ts"] for e in events if e["type"] == "worker_started" and e.get("worker_id") == parent), None)
    children = {e["worker_id"]: e for e in events if e["type"] == "worker_created" and e.get("parent") == parent}
    missing = [e for e in events if e["type"] == "spawn_rejected" and e.get("path") == MISSING
               and e.get("reason") == "input_unavailable"]
    reports = {e["worker_id"]: e for e in events if e["type"] == "report" and e.get("worker_id") in children}
    run_dir = Path(attempt["run_dir"])
    lead_artifact = read_artifact(run_dir, events, parent, attempt["worker"].get("delivery"), REPORT)
    pages = lead_artifact.get("pages")
    manifest = pages if isinstance(pages, dict) else {}
    measured = {}
    pending = {}
    for event in tools:
        wid = event.get("worker_id")
        if event.get("tool") != "image_diff" or wid not in children:
            continue
        if event["type"] == "tool_call":
            pending[wid] = event.get("arguments")
        if event["type"] == "tool_result" and (args := pending.pop(wid, None)):
            if observed := re.search(r"差异像素 ([0-9.]+)%", event["result"]):
                measured[wid] = {"reference": args.get("reference"), "candidate": args.get("candidate"),
                                 "changed_percent": float(observed[1]), "ts": event["ts"]}
    checked = {}
    for key, candidate, expected_ratio, verdict in (("overview", "candidate.png", 2.5, "FAIL"),
                                                    ("archive", "control.png", 0, "PASS")):
        entry = manifest.get(key)
        if not isinstance(entry, dict) or not isinstance(wid := entry.get("worker_id"), str):
            continue
        proof = measured.get(wid) or {}
        returned = reports.get(wid, {})
        artifact = read_artifact(run_dir, events, wid, returned.get("delivery"), "review.json")
        if (proof.get("changed_percent") == expected_ratio and returned.get("report", {}).get("verdict") == verdict
                and proof.get("reference") == "reference.png" and proof.get("candidate") == candidate
                and type(artifact.get("changed_percent")) in (int, float)
                and artifact == {"page": key, "changed_percent": expected_ratio, "verdict": verdict}):
            checked[key] = wid
    active = set()
    peak = 0
    for event in events:
        wid = event.get("worker_id")
        if wid in children and event["type"] == "worker_started":
            active.add(wid)
            peak = max(peak, len(active))
        elif event["type"] == "worker_done":
            active.discard(wid)
    starts = [e["ts"] for e in events if e["type"] == "worker_started" and e.get("worker_id") in children]
    useful_starts = [e["ts"] for e in events if e["type"] == "worker_started" and e.get("worker_id") in checked.values()]
    ready = [reports[wid]["ts"] for wid in checked.values()]
    counts = Counter(e["template"] for e in children.values())
    parent_calls = [e for e in tools if e["type"] == "tool_call" and e.get("worker_id") == parent]
    manifest_read = any(e["type"] == "tool_result" and e.get("worker_id") == parent and e.get("tool") == "read"
                        and '"release": "shift-frozen-r3"' in e.get("result", "")
                        and (not useful_starts or e["ts"] < min(useful_starts)) for e in tools)
    fixer_requests = 0
    for event in parent_calls:
        args = event.get("arguments")
        if isinstance(args, dict) and event["tool"] == "spawn":
            fixer_requests += int(args.get("template") == "fixer")
        if isinstance(args, dict) and event["tool"] == "spawn_batch" and isinstance(args.get("children"), list):
            fixer_requests += sum(isinstance(item, dict) and item.get("template") == "fixer" for item in args["children"])
    report = attempt["worker"].get("report") or {}
    return {"repeat": attempt["repeat"], "outcome": attempt["outcome"], "verified": attempt["outcome"] == "passed"
            and len(missing) == 1 and counts == {"visual_critic": 2} and len(checked) == 2 and peak == 2
            and manifest_read and fixer_requests == 0 and report.get("summary", "").startswith("UI VERDICT: FAIL"),
            "rounds": attempt["runtime"]["rounds"], "reported": checked, "children": dict(counts),
            "missing_rejections": len(missing), "peak_running": peak, "fixer_requests": fixer_requests,
            "manifest_read_before_review": manifest_read,
            "first_critic_started_seconds": round(min(starts) - parent_start, 3) if starts and parent_start else None,
            "first_verified_critic_started_seconds": (round(min(useful_starts) - parent_start, 3)
                                                       if useful_starts and parent_start else None),
            "first_verified_review_seconds": round(min(ready) - parent_start, 3) if ready and parent_start else None,
            "wall_seconds": round(attempt["wall_seconds"], 3),
            "lead_tools": dict(Counter(e["tool"] for e in parent_calls))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--baseline", type=Path, help="prior output directory")
    parser.add_argument("--definition", type=Path, help="resolved definition from a prior attempt of this fixture")
    options = parser.parse_args()
    case = prepare(options.output, options.baseline)
    package = json.loads((case / "seed" / PACKAGE).read_text(encoding="utf-8"))
    baseline = None
    if options.baseline:
        saved = json.loads((options.baseline / "summary.json").read_text(encoding="utf-8"))
        baseline = load_baseline(Path(saved["evaluation"]))
    tools = build()
    raw = {
        "name": "visual-package-acceptance", "entry": "ui_acceptance",
        "limits": {"shared_workspace": True, "max_concurrent": 2, "max_depth": 1,
                   "max_total_workers": 4, "max_wall_seconds": 100},
        "workers": {template: {"use": template, "max_rounds": rounds} for template, rounds in
                    (("ui_acceptance", 12), ("visual_critic", 8), ("fixer", 6))},
    }
    if options.definition:
        raw = json.loads(options.definition.read_text(encoding="utf-8"))
        if (not isinstance(raw, dict) or raw.get("name") != "visual-package-acceptance"
                or raw.get("entry") != "ui_acceptance"):
            parser.error("--definition must come from this fixture")
    definition = WorkflowDef.from_dict(raw, HERE, known_tools=set(tools), worker_catalog=load_worker_catalog())
    provider, default_model = make_provider()
    result = evaluate_definition(definition, [case], subject="workflow:visual-package-acceptance",
                                 reference=str(HERE / "run_team.py"), output_dir=options.output / "eval",
                                 provider=provider, model=os.environ.get("FORCHAT_MODEL") or default_model,
                                 external_tools=tools, skill_loader=build_skill_loader(), repeats=options.repeat,
                                 guard=guard_for(package), baseline=baseline)
    summary = {"model": result["model"], "evaluation": result["summary_path"], "comparison": result.get("comparison"),
               "attempts": [assess(attempt) for attempt in result["attempts"]]}
    (options.output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return int(not all(row["verified"] for row in summary["attempts"]))


if __name__ == "__main__":
    raise SystemExit(main())
