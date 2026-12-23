"""Run an analyst-to-author handoff, then validate the changed dispatch graph."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from run_case import (
    CASES,
    CLOSEOUT_CASES,
    ROOT,
    WORKFLOW_REVISION_CASE,
    guard_for,
    read_dispatch,
    read_events,
)

from forchat.checks import run_python_checks
from forchat.evaluation import evaluate_definition, evaluate_worker
from forchat.evaluation_artifacts import verified_artifacts
from forchat.evaluation_cases import write_json
from forchat.evaluation_cli import load_baseline, make_provider
from forchat.isolation import workspace
from forchat.primitives import WorkflowDef
from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.primitives.workspace import load_pinned_json
from forchat.tool_bridge import build, build_skill_loader
from forchat.workflow_validation import validate_workflow

HERE = Path(__file__).resolve().parent
MATERIAL = HERE / "meta-analyst-topology"
PACKAGE = "dispatch-review"
HANDOFF = "author-spec.json"
CHECKER = "checks/verify_author.py"
FILES = [f"{PACKAGE}/workflow.json", f"{PACKAGE}/prompts/root.md"]
LANES = "inputs/lanes.json"
LANES_REF = "inputs/lanes-ref.json"
DISPATCH_REQUEST = "dispatch-request.json"
MISSING = "pending/checks.json"
INITIAL_ROLE = "当前草稿只记录本轮仍待核对。调用 report FAIL。"
ANALYSE = ("读取 brief.md、草稿和工作区 workers/ 中的真实模板。针对这次拓扑修订形成作者可直接使用的规格。"
           "沿用 brief 指定的字段和验收条件。用 write_artifact 交 author-spec.json，再 report。")
AUTHOR = ("读取 author-spec.json、冻结的 brief.md 和给定草稿，按已验收的交接规格完成拓扑修订。"
          "root 用一次 spawn_batch 提交运行输入列出的所有目录，逐项传 paths、required_inputs 和 required_outputs。"
          "由宿主预检缺失输入，汇合已启动的 worker。把 brief 的收口字段、候选版本取值和列表顺序传进每个实际子任务。"
          "根 report 的 unresolved 只列预检未就绪的文件路径字符串，说明放 summary。"
          "只改规格给出的两个文件，保持其他包文件和参数。执行规格给出的冻结检查，"
          "candidate_files 绑定实际交付的两个文件，最后 report。")
AUTHOR_PREPARED = ("本轮另有 dispatch-request.json，是宿主从锁定分支声明与已验收输出契约生成的示例。"
                   "根节点的运行输入会给出对应的 spawn_batch 参数。root.md 应要求根原样提交这些参数，"
                   "再按实际预检结果汇合。批量参数由运行输入提供，根的工具和写权限沿用规格。")
TEAM_TASK = ("本轮核对 ready、blocked、pending 三个目录，按工作流配置与角色执行。"
             "只汇总当前结果，unresolved 给预检未就绪的文件，artifacts 只列实际交付的各目录收口文件。")


def prepare_analysis(folder, previous):
    case = folder / "analysis-input/case"
    if previous:
        shutil.copytree(previous / "analysis-input", case.parent)
        return case
    seed = case / "seed"
    (seed / PACKAGE / "prompts").mkdir(parents=True)
    initial = {"name": PACKAGE, "entry": "root", "version": 1,
               "workers": {"root": {"role_file": "prompts/root.md", "tools": ["report"], "can_spawn": [], "max_rounds": 14}},
               "limits": {"shared_workspace": True, "max_concurrent": 2, "max_depth": 1, "max_total_workers": 3}}
    write_json(seed / PACKAGE / "workflow.json", initial)
    write_json(seed / PACKAGE / "workflow.package.json", {
        "schema_version": "1", "id": PACKAGE, "name": "Dispatch Review", "version": "1.0.0",
        "entry": "workflow.json", "permissions": ["filesystem"],
    })
    (seed / PACKAGE / "prompts/root.md").write_text(INITIAL_ROLE, encoding="utf-8")
    shutil.copy2(MATERIAL / "brief.md", seed / "brief.md")
    shutil.copy2(MATERIAL / "grade_analysis.py", case / "grade.py")
    shutil.copy2(HERE / "check_authored_package.py", case / "author-check.py")
    shutil.copy2(CASES / "check_support.py", case.parent / "check_support.py")
    (seed / "inputs").mkdir()
    for file in ("candidate.json", "checks.json"):
        shutil.copy2(CASES / "workflow-batch-closure/seed/ready" / file, seed / "inputs" / f"example-{file}")
    write_json(seed / LANES, {name: {"paths": [name], "required_inputs": [f"{name}/candidate.json", f"{name}/checks.json"],
                                    "required_outputs": [f"{name}/closure.json"]}
                              for name in ("ready", "blocked", "pending")})
    reference = {"path": LANES, "sha256": hashlib.sha256((seed / LANES).read_bytes()).hexdigest()}
    write_json(seed / LANES_REF, reference)
    for name in ("delivery_closer", "delivery_integrator", "validator"):
        shutil.copytree(ROOT / "extensions/official_workers/workers" / name, seed / "workers" / name)
    write_json(case / "fixture.json", {
        "id": "meta-analyst-topology", "input": {"seed": "seed", "task": ANALYSE + " lanes 使用冻结引用 " + json.dumps(reference)},
        "expected": {"worker_verdict": "PASS", "runtime_limits": {"rounds": 14, "compactions": 0},
                     "checks": [{"name": "配置缺口、现有模板复用和可运行交接", "script": "grade.py", "artifact": HANDOFF}]},
    })
    return case


def prepare_team(folder, previous):
    suite = folder / "team-input"
    case = suite / "case"
    if previous:
        shutil.copytree(previous / "team-input", suite)
        return case
    shutil.copytree(CASES / "workflow-batch-closure", case, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copy2(CASES / "check_support.py", suite / "check_support.py")
    pending = case / "seed/pending"
    pending.mkdir()
    write_json(pending / "candidate.json", {"candidate": "train-33", "required": ["smoke", "compile"]})
    fixture = json.loads((case / "fixture.json").read_text(encoding="utf-8"))
    fixture["id"] = "workflow-dispatch-review-mixed"
    fixture["input"]["task"] = TEAM_TASK
    fixture["expected"]["runtime_limits"]["rounds"] = 26
    write_json(case / "fixture.json", fixture)
    return case


def analysis_guard(case, check_handoff):
    base = guard_for([], case_name="meta-analyst-handoff")

    def guard(name, raw, scope):
        problem = base(name, raw, scope)
        if problem or not check_handoff or name != "write_artifact":
            return problem
        args = json.loads(raw)
        if args.get("name") != HANDOFF:
            return None
        content = args.get("content")
        if not isinstance(content, str):
            return "交接附件应为 JSON 文本。"
        with TemporaryDirectory(prefix="forchat-handoff-") as temporary:
            candidate = Path(temporary) / HANDOFF
            candidate.write_text(content, encoding="utf-8")
            result = run_python_checks([{"script": str(case / "grade.py"), "args": [str(candidate)]}],
                                       workspace(), 20, trusted_root=case)
        if result["status"] == "pass":
            return None
        error = result["checks"][0].get("stderr") or ""
        # Show the rejected field. The sealed grading values stay with the checker.
        match = re.search(r'assert\s+\w+\["([a-z_]+)"\]', error)
        field = match[1] if match else "顶层字段或 JSON 类型"
        shape = {
            "edge": "change.edge 应是一条派发边的二元数组，元素为两个模板名字符串。",
            "missing_input": "gap.missing_input 应是固定反例实际缺失的相对文件路径字符串；gap.analysis 也应是字符串。",
            "candidate_source": "output 的版本和排序来源要使用样例候选文件中的真实字段名。",
            "paths": "每个候选都声明计划的目录和收口输出，缺输入的候选也一样；由宿主预检决定是否创建实例。",
            "lanes": "lanes 直接使用输入中冻结计划的 path 与 sha256 引用。",
        }.get(field, "按 brief 核对类型、字段和值。")
        return f"交接附件验收失败（{field}）。{shape}修正后再提交同名附件。"

    return guard


def evaluate_draft(analysis_case, case, folder, provider, model, tools, skills):
    path = analysis_case / "seed" / PACKAGE / "workflow.json"
    draft = WorkflowDef.load(path, known_tools=set(tools))
    result = evaluate_definition(draft, [case], subject=f"workflow:{PACKAGE}", reference=str(path), output_dir=folder,
                                 provider=provider, model=model, external_tools=tools, skill_loader=skills)
    attempt = result["attempts"][0]
    return {"summary": result["summary_path"], "outcome": attempt["outcome"], "dispatch": read_dispatch(attempt["run_dir"])}


def compile_dispatch(case, spec):
    reference = spec.get("lanes")
    if not isinstance(reference, dict) or set(reference) != {"path", "sha256"}:
        return None, None
    lanes, path, digest = load_pinned_json((case / "seed").resolve(), reference, None, ())
    contract = spec["output"]
    fields = "、".join(contract["fields"])
    children = []
    for name, lane in lanes.items():
        candidate, checks = lane["required_inputs"]
        task = (f"核对 {name} 目录。读取 {candidate} 和 {checks}，"
                f"按该版本与必检项对账。只写 {lane['required_outputs'][0]}，字段仅有 {fields}。"
                f"版本取 {name}/{contract['candidate_source']}；passed、failed、missing 的顺序按 {name}/{contract['order_source']}。"
                "仅当期版本证据可用，失败或缺失皆为 FAIL；按产物真实判定 report。")
        children.append({"template": spec["change"]["edge"][1], "dedupe_key": name, "task": task, **lane})
    return {"children": children, "wait": False}, {"path": path, "sha256": digest}


def prepare_run_input(team_case, folder, dispatch):
    target = folder / "team-input/case"
    shutil.copytree(team_case, target)
    shutil.copy2(team_case.parent / "check_support.py", target.parent / "check_support.py")
    fixture = json.loads((target / "fixture.json").read_text(encoding="utf-8"))
    fixture["input"]["task"] += "\n把下面的完整参数原样提交给 spawn_batch：\n" + json.dumps(dispatch, ensure_ascii=False)
    write_json(target / "fixture.json", fixture)
    return target


def prepare_author(analysis_case, team_case, folder, content, dispatch=None):
    case = folder / "case"
    seed = case / "seed"
    shutil.copytree(analysis_case / "seed" / PACKAGE, seed / PACKAGE)
    shutil.copytree(analysis_case / "seed/workers", seed / "workers")
    shutil.copy2(analysis_case / "seed/brief.md", seed / "brief.md")
    if (analysis_case / "seed/inputs").is_dir():
        shutil.copytree(analysis_case / "seed/inputs", seed / "inputs")
    (seed / HANDOFF).write_bytes(content)
    if dispatch is not None:
        write_json(seed / DISPATCH_REQUEST, dispatch)
    shutil.copy2(analysis_case / "author-check.py", case / "check.py")
    (seed / "checks").mkdir()
    shutil.copy2(MATERIAL / "verify_author.py", seed / CHECKER)
    write_json(seed / "runtime.json", {
        "repository": str(ROOT), "case_roots": [str(CASES), str(team_case.resolve())],
        "initial": json.loads((seed / PACKAGE / "workflow.json").read_text(encoding="utf-8")),
    })
    write_json(seed / PACKAGE / "validation.plan.json", {
        "workers": {"closer": [str(path) for path in CLOSEOUT_CASES]},
        "integration": [str((team_case / "fixture.json").resolve())],
    })
    write_json(case / "fixture.json", {
        "id": "workflow-author-topology-handoff", "input": {"seed": "seed", "task": AUTHOR + (AUTHOR_PREPARED if dispatch else "")},
        "expected": {"worker_verdict": "PASS", "runtime_limits": {"rounds": 16, "compactions": 0},
                     "required_check_runs": [{"script": CHECKER, "candidate_files": FILES}],
                     "checks": [{"name": "授权拓扑差分与真实加载", "script": "check.py"}]},
    })
    return case


def assess_team(validation, planned=None):
    if not validation.get("integration"):
        return {"accepted": False, "blocked_at": validation.get("blocked_at"), "status": validation["status"],
                "error": validation.get("error")}
    result = validation["integration"]["attempts"][0]
    events = read_events(result["run_dir"])
    dispatch = read_dispatch(result["run_dir"])
    root = result["worker"]["id"]
    rejects = [row for row in events if row["type"] == "spawn_rejected" and row.get("worker_id") == root]
    calls = [row for row in events if row["type"] == "tool_call" and row.get("worker_id") == root
             and row.get("tool") == "spawn_batch"]
    declared = planned is None or dispatch_preserved(result["run_dir"], root, planned)
    report = result["worker"].get("report") or {}
    children = {tuple(Path(path).as_posix() for path in child["scope"]): child for child in dispatch["children"]}
    actual = {name[0]: child["verdict"] for name, child in children.items() if len(name) == 1}
    expected = {"ready": "PASS", "blocked": "FAIL"}
    authorized = all(child["template"] == "closer" and child["report_accepted"] and child["end_reason"] == "stop"
                     and child["inputs"] == [f"{name[0]}/candidate.json", f"{name[0]}/checks.json"]
                     and child["outputs"] == [f"{name[0]}/closure.json"]
                     for name, child in children.items() if len(name) == 1)
    accepted = (validation["status"] == "passed" and actual == expected and authorized and len(dispatch["children"]) == 2
                and dispatch["peak_concurrent_children"] == 2 and len(calls) == 1 and len(rejects) == 1 and declared
                and rejects[0].get("path") == MISSING and rejects[0]["reason"] == "input_unavailable"
                and report.get("unresolved") == [MISSING]
                and set(report.get("artifacts", [])) == {"ready/closure.json", "blocked/closure.json"})
    return {"accepted": accepted, "status": validation["status"], "dispatch": dispatch, "verdicts": actual,
            "unready_paths": [row.get("path") for row in rejects], "batch_calls": len(calls), "declarations_preserved": declared,
            "runtime_checks": result["runtime_checks"], "reported_unresolved": report.get("unresolved"),
            **dispatch_times(events, root, dispatch["children"] if accepted else []),
            "wall_seconds": round(result["wall_seconds"], 3)}


def dispatch_preserved(run_dir, root, planned):
    from forchat.primitives.store import EventLog

    def declarations(items):
        return [{key: item.get(key) for key in ("template", "paths", "required_inputs", "required_outputs")}
                for item in items]

    log = EventLog(run_dir)
    try:
        calls = [item.get("arguments") for item in log.iter_events("tools") if item["type"] == "tool_call"
                 and item.get("worker_id") == root and item.get("tool") == "spawn_batch"]
    finally:
        log.close()
    if len(calls) != 1 or not isinstance(calls[0], dict) or calls[0].get("wait", False):
        return False
    children = calls[0].get("children")
    return (isinstance(children, list) and all(isinstance(item, dict) for item in children)
            and declarations(children) == declarations(planned["children"]))


def dispatch_times(events, root, accepted_children):
    starts = [item for item in events if item["type"] == "worker_started"]
    parent = next((item["ts"] for item in starts if item["worker_id"] == root), None)
    child = next((item["ts"] for item in starts if item["worker_id"] != root), None)
    accepted = {item["worker_id"] for item in accepted_children}
    delivered = next((item["ts"] for item in events if item["type"] == "report" and item["worker_id"] in accepted), None)
    return {key: round(stamp - parent, 3) if stamp is not None and parent is not None else None
            for key, stamp in (("first_open_seconds", child), ("first_accepted_seconds", delivered))}


def produce(attempt, case, team_case, folder, provider, model, tools, skills):
    artifacts = verified_artifacts(Path(attempt["run_dir"]), read_events(attempt["run_dir"]),
                                   worker_id=attempt["worker"]["id"], delivery=attempt["worker"]["delivery"], names={HANDOFF})
    if attempt["outcome"] != "passed" or HANDOFF not in artifacts:
        return {"accepted": False, "stage": "analysis", "outcome": attempt["outcome"]}
    spec = artifacts[HANDOFF]
    content = spec.read_bytes()
    dispatch, reference = compile_dispatch(case, json.loads(content))
    if dispatch is not None:
        team_case = prepare_run_input(team_case, folder, dispatch)
    author_case = prepare_author(case, team_case, folder / "author-input", content, dispatch)
    author = evaluate_worker("workflow_author", [author_case], output_dir=folder / "author", provider=provider, model=model,
                             guard=guard_for([{"script": CHECKER, "candidate_files": FILES}], case_name=WORKFLOW_REVISION_CASE))
    author_attempt = author["attempts"][0]
    result = {"accepted": False, "stage": "author", "spec_sha256": spec.digest, "spec": str(spec.path),
              "author_input": str((author_case / "seed" / HANDOFF).resolve()), "author_summary": author["summary_path"],
              "author_outcome": author_attempt["outcome"], "lane_reference": reference}
    if author["passed"] == author["total"]:
        package = Path(author_attempt["workspace"]) / PACKAGE
        catalog = load_worker_catalog(package.parent / "workers")
        workflow = WorkflowDef.load(package / "workflow.json", known_tools=set(tools), worker_catalog=catalog)
        validation = validate_workflow(package, package / "validation.plan.json", output=folder / "validation",
                                       provider=provider, model=model, external_tools=tools, skill_loader=skills,
                                       allowed_case_roots=(CASES, team_case.resolve()), known_definition=workflow)
        result.update(stage="run", package=str(package), validation=validation["result_path"], **assess_team(validation, dispatch))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, help="a prior output directory with the same cases and model")
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--validate-handoff", action="store_true", help="check proposed attachment bytes before accepting the write")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    folder = args.output.resolve()
    case = prepare_analysis(folder, args.baseline)
    team = prepare_team(folder, args.baseline)
    provider, default_model = make_provider()
    model = os.environ.get("FORCHAT_MODEL") or default_model
    tools = build()
    exec_tools = {name: tools[name] for name in ("read", "write_file")}
    skills = build_skill_loader()
    baseline = None
    if args.baseline:
        previous = json.loads((args.baseline / "summary.json").read_text(encoding="utf-8"))
        baseline = load_baseline(Path(previous["analysis"]))
        draft = previous["draft"]
    else:
        draft = evaluate_draft(case, team, folder / "draft", provider, model, exec_tools, skills)
    analysis = evaluate_worker("meta_analyst", [case], output_dir=folder / "analysis", provider=provider, model=model,
                               guard=analysis_guard(case, args.validate_handoff), repeats=args.repeat, baseline=baseline)
    summary = {"model": model, "analysis": analysis["summary_path"], "draft": draft,
               "handoff_validation": args.validate_handoff, "attempts": []}
    for index, attempt in enumerate(analysis["attempts"], 1):
        proof = produce(attempt, case, team, folder / f"handoff-{index}", provider, model, exec_tools, skills)
        summary["attempts"].append({"analysis_outcome": attempt["outcome"], "analysis_rounds": attempt["runtime"]["rounds"],
                                    "analysis_seconds": round(attempt["wall_seconds"], 3), **proof})
        write_json(folder / "summary.json", summary)
        print(json.dumps(summary["attempts"][-1], ensure_ascii=False), flush=True)
    return int(not all(row["accepted"] for row in summary["attempts"]))


if __name__ == "__main__":
    raise SystemExit(main())
