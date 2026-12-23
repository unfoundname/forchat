"""Evaluate catalog workers against fixed local cases."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from examples.authorization_case import CASE as AUTHORIZATION_CASE  # noqa: E402
from examples.authorization_case import verify_authorization_gap  # noqa: E402
from examples.closeout_evidence import bind_closeout_report  # noqa: E402
from forchat.check_specs import check_key  # noqa: E402
from forchat.evaluation import evaluate_definition, evaluate_worker, isolate_workflow_worker  # noqa: E402
from forchat.evaluation_artifacts import verified_artifacts  # noqa: E402
from forchat.evaluation_cases import load_case, write_json  # noqa: E402
from forchat.evaluation_cli import load_baseline, make_provider  # noqa: E402
from forchat.evaluation_evidence import accepted_report  # noqa: E402
from forchat.isolation import resolve_path  # noqa: E402
from forchat.primitives import EventLog, WorkflowDef  # noqa: E402
from forchat.primitives.worker_catalog import load_worker_catalog  # noqa: E402
from forchat.tool_bridge import build, cli_tools  # noqa: E402
from forchat.workflow_validation import validate_workflow  # noqa: E402

CASES = ROOT / "examples/worker-evals"
MCP_CASES = {"file-scout-corpus", "code-grapher-package", "code-reviewer-stale-candidate"}
AUTHOR_CASE = "worker-author-local"
REUSE_CASE = "worker-author-reuse"
OVERLAP_TASK = "worker-author-overlap-task"
OVERLAP_GAP = "worker-author-overlap-gap"
OVERLAP_CASES = {OVERLAP_TASK, OVERLAP_GAP}
META_CASE = "meta-analyst-handoff"
WORKFLOW_AUTHOR_CASE = "workflow-author-closure"
WORKFLOW_REVISION_CASE = "workflow-author-revision"
AUTHOR_CASES = {AUTHOR_CASE, REUSE_CASE, WORKFLOW_AUTHOR_CASE, WORKFLOW_REVISION_CASE,
                AUTHORIZATION_CASE, *OVERLAP_CASES}
REUSE_TEMPLATES = ("delivery_closer", "delivery_integrator")
OVERLAP_TEMPLATES = (*REUSE_TEMPLATES, "validator")
LOADER_CASES = {"validator-scope-matrix": ["run_checks"], AUTHOR_CASE: ["read"],
                REUSE_CASE: ["read", "write_file"],
                OVERLAP_TASK: ["read", "write_file"], OVERLAP_GAP: ["run_checks"],
                AUTHORIZATION_CASE: ["run_checks"],
                WORKFLOW_AUTHOR_CASE: ["read", "write_file"], WORKFLOW_REVISION_CASE: ["read", "write_file"]}
CLOSEOUT_CASES = [CASES / name / "fixture.json" for name in ("delivery-closer-ready", "delivery-closer")]
LOCAL_CASES = ("data-auditor-integrity", "metric-auditor-score-table", "repro-checker-rerun",
               *LOADER_CASES, META_CASE, *sorted(MCP_CASES))


def guard_for(required_checks, *, case_name=""):
    allowed = {check_key(check) for check in required_checks}
    author_outputs = {path for check in required_checks for path in check.get("candidate_files", [])}

    def guard(name, raw, _scope):
        if case_name == META_CASE and name in {"web_fetch", "web_search"}:
            return "本地规格已有冻结资料，请用提供的输入。"
        if name == "bash":
            return "本案只允许冻结的本地检查器，请用 run_checks。"
        if name == "run_checks":
            checks = json.loads(raw).get("checks")
            if not isinstance(checks, list) or not checks or any(check_key(check) not in allowed for check in checks):
                return "本案只允许运行固定案例声明的检查器。"
        if case_name in AUTHOR_CASES and name in ("git", "write_file", "edit_file"):
            path = json.loads(raw).get("path")
            if name == "git" or not isinstance(path, str) or resolve_path(path) not in {
                resolve_path(output) for output in author_outputs
            }:
                return "本案只能写入规格指定的交付文件。"
        if case_name == "file-scout-corpus" and name.startswith("mcp__paper__"):
            args = json.loads(raw)
            corpus = resolve_path("corpus")
            if name.endswith("__search_documents"):
                root = args.get("root") or "."
                if not isinstance(root, str) or resolve_path(root) != corpus:
                    return "本案只检索工作区的 corpus 目录。"
            elif name in ("mcp__paper__read_document", "mcp__paper__document_outline"):
                path = args.get("path")
                if not isinstance(path, str) or not resolve_path(path).is_relative_to(corpus):
                    return "本案只读取工作区 corpus 内的文档。"
            else:
                return "本案只允许文档检索和读取。"
        if case_name == "code-grapher-package" and name.startswith("mcp__code_graph__"):
            path = json.loads(raw).get("path") or "."
            if not isinstance(path, str) or not resolve_path(path).is_relative_to(resolve_path("graphpkg")):
                return "本案只分析工作区 graphpkg 内的源码。"
        if case_name == "code-reviewer-stale-candidate":
            if name in ("git", "mcp__code_review__review_diff"):
                return "本案使用冻结的 change.diff。"
            if name == "mcp__code_review__review_file":
                path = json.loads(raw).get("path")
                if not isinstance(path, str) or resolve_path(path) != resolve_path("formatter.py"):
                    return "本案只审查当前 formatter.py。"
        return None

    return guard


def prepare_case(case_name, output, *, catalog_source=None):
    if case_name not in LOADER_CASES and case_name != META_CASE:
        return CASES / case_name, output
    case = output / "case"
    shutil.copytree(Path(__file__).resolve().with_name(case_name), case,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    if case_name in {REUSE_CASE, META_CASE, *OVERLAP_CASES}:
        catalog = catalog_source or ROOT / "extensions/official_workers/workers"
        templates = OVERLAP_TEMPLATES if case_name in OVERLAP_CASES else REUSE_TEMPLATES
        for name in templates:
            shutil.copytree(catalog / name, case / "seed/workers" / name)
    if case_name == META_CASE:
        for path in ("CONTEXT.md", "AGENTS.md", "examples/workflows/minimal/workflow.json",
                     "forchat/primitives/worker_catalog.py"):
            target = case / "seed" / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / path, target)
        return case, output / "eval"
    profile = {
        "repository": str(ROOT), "available_tools": LOADER_CASES[case_name],
    }
    if case_name in AUTHOR_CASES:
        shutil.copyfile(Path(__file__).with_name("check_authored_package.py"), case / "check.py")
    if case_name in {WORKFLOW_AUTHOR_CASE, WORKFLOW_REVISION_CASE}:
        profile["case_roots"] = [str(CASES)]
        plan = {
            "workers": {"closer": [str(path) for path in CLOSEOUT_CASES]},
            "integration": [str(CASES / "workflow-batch-closure/fixture.json")],
        }
        write_json(case / "seed/supplied-plan.json", plan)
        if case_name == WORKFLOW_REVISION_CASE:
            package = case / "seed/batch-closure"
            write_json(package / "validation.plan.json", plan)
            content = (package / "prompts/root.md").read_bytes()
            profile["root_prompt"] = {"bytes": len(content), "sha256": sha256(content).hexdigest()}
            source = Path(__file__).with_name(WORKFLOW_AUTHOR_CASE) / "seed/checks/verify_author.py"
            shutil.copyfile(source, case / "seed/checks/verify_workflow_load.py")
    (case / "seed/runtime.json").write_text(json.dumps(profile), encoding="utf-8")
    return case, output / "eval"


def write_case_task(case, task):
    manifest = case / "fixture.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["input"]["task"] = task
    write_json(manifest, data)


def write_material_task(case, instruction, brief, templates):
    paths = (brief, *(f"workers/{name}/{filename}" for name in templates for filename in ("worker.json", "role.md")))
    materials = {path: (case / "seed" / path).read_bytes().decode("utf-8") for path in paths}
    write_case_task(case, instruction + "\n\n本轮输入\n" + json.dumps(materials, ensure_ascii=False, indent=2))


def prepare_analysis_task(case):
    """Inline the frozen brief and the candidate templates for this case."""
    write_material_task(
        case,
        "根据下方需求与两个候选模板的原文，拟出可由 worker_author 直接执行的规格。"
        "这些是本轮完整的输入材料；候选角色文档仅供判断是否复用。遇到具体不一致时，再查对应资料。"
        "用 write_artifact 提交 author-spec.json，随后 report。保留输入和模板，验收在宿主执行。",
        "brief.md", REUSE_TEMPLATES,
    )


def prepare_overlap_task(case):
    fixture = load_case(case)
    scope, = fixture.fixture.expected["required_check_runs"]
    args = {"checks": [{"script": scope["script"]}], "candidate_files": scope["candidate_files"]}
    write_material_task(
        case,
        "下方已经读入本次规格及获准模板的原文。判断差异属于任务输入还是现有权限下的能力缺口。"
        "只交付规格授权的文件，再用给定参数执行 run_checks。"
        "通过后直接引用实际回执并 report。出现具体不一致时再查受影响文件。"
        f"\n\n检查参数\n{json.dumps(args, ensure_ascii=False)}",
        "overlap.md", OVERLAP_TEMPLATES,
    )


def prepare_revision_task(case):
    fixture = load_case(case)
    scope, = fixture.fixture.expected["required_check_runs"]
    target, = scope["candidate_files"]
    content = (fixture.seed / target).read_bytes()
    payload = {
        "edit_file": {"path": target, "old_string": content.decode("utf-8").rstrip().splitlines()[-1],
                      "expected_sha256": sha256(content).hexdigest()},
        "run_checks": {"checks": [{"script": scope["script"]}], "candidate_files": [target]},
    }
    spec = (fixture.seed / "revision-spec.md").read_text(encoding="utf-8")
    write_case_task(
        case,
        "本次是已授权的现有草稿修订。以下是冻结的变更说明、目标末行和加载检查的参数。"
        "用 edit_file 将末行原样放回，并在其后追加本次规则。"
        "下发给子 worker 的任务应继续要求其 report.verdict 与 closure.json 的业务判定一致。"
        "完成后按给出的 run_checks 参数复验并 report。遇到具体冲突时查受影响的文件。"
        "\n\n变更说明\n" + spec + "\n\n操作参数\n" + json.dumps(payload, ensure_ascii=False),
    )


def worker_verification(result, worker):
    return {
        "worker": str(worker), "summary_path": result["summary_path"],
        "accepted": result["passed"] == result["total"], "passed": result["passed"], "total": result["total"],
        "cases": [{
            "id": row["fixture_id"], "outcome": row["outcome"],
            "expected": row["expected_worker_verdict"], "reported": (row["worker"]["report"] or {}).get("verdict"),
        } for row in result["attempts"]],
    }


def verify_authored_worker(attempt, case, destination, provider, model):
    worker = Path(attempt["workspace"]) / "workers/locale-key-auditor"
    result = evaluate_worker(worker, [worker / "case", case.root / "holdout"], output_dir=destination,
                             provider=provider, model=model)
    return worker_verification(result, worker)


def verify_reused_worker(attempt, _case, destination, provider, model, *, cases=CLOSEOUT_CASES):
    workspace = Path(attempt["workspace"])
    reference_path = workspace / "reuse.json"
    reference = json.loads(reference_path.read_text(encoding="utf-8"))
    name = reference["use"]
    catalog = load_worker_catalog(workspace / "workers")
    local_tools = build()
    tools = {tool: local_tools[tool] for tool in LOADER_CASES[REUSE_CASE]}
    definition = WorkflowDef.from_dict({
        "name": "verify-worker-reuse", "entry": name, "workers": {name: reference},
    }, base_dir=workspace, known_tools=set(tools), worker_catalog=catalog)
    isolated = isolate_workflow_worker(definition, name, tools)
    result = evaluate_definition(
        isolated, cases, subject=f"worker:{name}", reference=str(reference_path),
        output_dir=destination, provider=provider, model=model, external_tools=tools, skill_loader=lambda _: None,
    )
    return {**worker_verification(result, name), "reference": str(reference_path)}


def verify_overlap_task(attempt, case, destination, provider, model):
    task = Path(attempt["workspace"]) / "task.txt"
    transferred = destination / "case"
    shutil.copytree(case.root / "holdout", transferred)
    write_case_task(transferred, task.read_bytes().decode("utf-8"))
    result = verify_reused_worker(attempt, case, destination / "eval", provider, model, cases=[transferred])
    return {**result, "authored_task": str(task)}


def verify_overlap_gap(attempt, case, destination, provider, model):
    worker = Path(attempt["workspace"]) / "workers/candidate-check"
    ready = case.root / "holdout"
    blocked = destination / "blocked"
    shutil.copytree(ready, blocked)
    (blocked / "seed/release.txt").write_text("release-not-ready\n", encoding="utf-8")
    path = blocked / "fixture.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["id"] += "-blocked"
    data["expected"]["worker_verdict"] = "FAIL"
    data["expected"]["required_check_runs"][0]["expected_status"] = "fail"
    write_json(path, data)
    checks = load_case(ready).fixture.expected["required_check_runs"]
    tools = build()
    result = evaluate_worker(
        worker, [ready, blocked], output_dir=destination / "eval", provider=provider, model=model,
        external_tools={name: tools[name] for name in LOADER_CASES[OVERLAP_GAP]}, guard=guard_for(checks),
    )
    return worker_verification(result, worker)


def read_events(run_dir):
    log = EventLog(run_dir)
    try:
        return log.read()
    finally:
        log.close()


def read_dispatch(run_dir):
    events = read_events(run_dir)
    children = {row["worker_id"]: row for row in events if row["type"] == "worker_created" and row["depth"] == 1}
    reports = {row["worker_id"]: row["report"]["verdict"]
               for row in events if row["type"] == "report" and row["worker_id"] in children}
    reasons = {row["worker_id"]: row["reason"] for row in events if row["type"] == "worker_done"}
    finished = next((row for row in reversed(events) if row["type"] == "run_finished"), {})
    return {
        "peak_concurrent_children": finished.get("scheduler", {}).get("peak_running", 0),
        "report_denials": [
            {"worker_id": row["worker_id"], "reason": row["reason"]}
            for row in events if row["type"] == "tool_denied" and row.get("tool") == "report"
            and row.get("worker_id") in children
        ],
        "children": [
            {
                "worker_id": wid, "template": row["template"], "scope": row.get("scope", []),
                "inputs": sorted(row.get("dispatch_preflight", {}).get("inputs", {})),
                "outputs": row.get("dispatch_preflight", {}).get("outputs", []),
                "verdict": reports.get(wid), "report_accepted": accepted_report(events, wid),
                "end_reason": reasons.get(wid),
            }
            for wid, row in children.items()
        ],
    }


def accepted_dispatch(dispatch, expected=None):
    children = {tuple(Path(path).as_posix() for path in child["scope"]): child for child in dispatch["children"]}
    if expected is None:
        expected = {"ready": "PASS", "blocked": "FAIL"}
    if (dispatch["peak_concurrent_children"] != 2 or len(dispatch["children"]) != 2
            or set(children) != {(name,) for name in expected}):
        return False
    for name, verdict in expected.items():
        child = children[(name,)]
        if (child["template"] != "closer" or child["verdict"] != verdict
                or not child["report_accepted"] or child["end_reason"] != "stop"
                or child["inputs"] != [f"{name}/candidate.json", f"{name}/checks.json"]
                or child["outputs"] != [f"{name}/closure.json"]):
            return False
    return True


def evaluate_closure(package, destination, provider, model, *, guard=None):
    tools = build()
    result = validate_workflow(
        package, package / "validation.plan.json", output=destination, provider=provider, model=model,
        external_tools={name: tools[name] for name in LOADER_CASES[WORKFLOW_AUTHOR_CASE]},
        skill_loader=lambda _: None, allowed_case_roots=(CASES,), guard=guard,
    )
    row = {"package": str(package), "validation_path": result["result_path"], "status": result["status"],
           "accepted": False}
    if result["integration"] is not None:
        attempt = result["integration"]["attempts"][0]
        dispatch = read_dispatch(attempt["run_dir"])
        row["dispatch"] = dispatch
        row["accepted"] = result["status"] == "passed" and accepted_dispatch(dispatch)
    return row


def verify_authored_workflow(attempt, _case, destination, provider, model):
    result = evaluate_closure(Path(attempt["workspace"]) / "batch-closure", destination, provider, model,
                              guard=bind_closeout_report)
    result["bind_verdict"] = True
    return result


def check_blocker_handoff(attempt):
    workspace = Path(attempt["workspace"])
    expected = []
    for group in ("ready", "blocked"):
        result = json.loads((workspace / group / "closure.json").read_text(encoding="utf-8"))
        for field, status in (("failed", "FAIL"), ("missing", "MISSING")):
            expected.extend(f"{result['candidate']}|{check}|{status}" for check in result[field])
    actual = attempt["worker"]["report"].get("unresolved", [])
    return {"passed": sorted(actual) == sorted(expected), "expected": sorted(expected), "reported": actual}


def verify_revised_workflow(attempt, case, destination, provider, model):
    row = verify_authored_workflow(attempt, case, destination, provider, model)
    if row["accepted"]:
        validation = json.loads(Path(row["validation_path"]).read_text(encoding="utf-8"))
        handoff = check_blocker_handoff(validation["integration"]["attempts"][0])
        row.update({"blocker_handoff": handoff, "accepted": handoff["passed"]})
    return row


def evaluate_case(case, case_name, destination, provider, model, *, tools=None, repeats=1, baseline=None):
    return evaluate_worker(
        case.fixture.metadata["suggested_worker"], [case], output_dir=destination, provider=provider, model=model,
        external_tools=tools, guard=guard_for(case.fixture.expected.get("required_check_runs", []), case_name=case_name),
        repeats=repeats, baseline=baseline,
    )


def verify_analysed_spec(attempt, _case, destination, provider, model):
    run = Path(attempt["run_dir"])
    name = "author-spec.json"
    files = verified_artifacts(
        run, read_events(run), worker_id=attempt["worker"]["id"], delivery=attempt["worker"]["delivery"],
        names={name},
    )
    if name not in files:
        return {"accepted": False, "error": "accepted spec artifact is no longer available"}
    content = files[name].read_bytes()
    spec = json.loads(content)
    case_path, output = prepare_case(REUSE_CASE, destination / "author",
                                     catalog_source=Path(attempt["workspace"]) / "workers")
    (case_path / "seed/reuse-spec.md").unlink()
    staged = case_path / "seed" / name
    staged.write_bytes(content)
    handoff = spec["handoff"]
    check = handoff["check"]
    check_args = {"checks": [{"script": check["script"]}], "candidate_files": check["candidate_files"]}
    write_case_task(
        case_path,
        f"读取 {name} 并核对已选模板的 manifest 与 role。宿主已验收此交接规格。"
        f"只写 {handoff['artifact']}，文件内容为 {json.dumps(spec['reuse'], ensure_ascii=False)}。"
        f"随后直接调用 run_checks，参数为 {json.dumps(check_args, ensure_ascii=False)}。"
        "通过就用该回执 report。只有出现具体不一致时再查受影响的输入。",
    )
    case = load_case(case_path)
    author = evaluate_case(case, REUSE_CASE, output, provider, model)
    row = {
        "spec": str(files[name].path), "spec_sha256": files[name].digest,
        "author_input": str(staged.resolve()), "author_summary": author["summary_path"], "accepted": False,
    }
    if author["passed"] == author["total"]:
        reuse = verify_reused_worker(author["attempts"][0], case, destination / "reuse", provider, model)
        row.update({"reused_worker": reuse, "accepted": reuse["accepted"]})
    return row


CLOSED_LOOPS = {
    AUTHOR_CASE: ("generated_workers", verify_authored_worker),
    REUSE_CASE: ("reused_workers", verify_reused_worker),
    OVERLAP_TASK: ("reused_workers", verify_overlap_task),
    OVERLAP_GAP: ("generated_workers", verify_overlap_gap),
    AUTHORIZATION_CASE: ("authorization_cases", verify_authorization_gap),
    WORKFLOW_AUTHOR_CASE: ("generated_workflows", verify_authored_workflow),
    WORKFLOW_REVISION_CASE: ("revised_workflows", verify_revised_workflow),
    META_CASE: ("spec_handoffs", verify_analysed_spec),
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--case", choices=LOCAL_CASES, default=LOCAL_CASES[0])
    parser.add_argument("--prepared-analysis", action="store_true",
                        help="supply the frozen brief and catalog entries in the analyst's task")
    parser.add_argument("--prepared-revision", action="store_true",
                        help="supply the frozen edit anchor and check parameters")
    parser.add_argument("--prepared-overlap", action="store_true",
                        help="supply the frozen overlap request, catalog entries and check parameters")
    args = parser.parse_args()
    if args.prepared_analysis and args.case != META_CASE:
        parser.error("--prepared-analysis requires --case meta-analyst-handoff")
    if args.prepared_revision and args.case != WORKFLOW_REVISION_CASE:
        parser.error("--prepared-revision requires --case workflow-author-revision")
    if args.prepared_overlap and args.case not in OVERLAP_CASES:
        parser.error("--prepared-overlap requires a worker-author-overlap case")
    case_path, destination = prepare_case(args.case, args.output)
    if args.prepared_analysis:
        prepare_analysis_task(case_path)
    if args.prepared_revision:
        prepare_revision_task(case_path)
    if args.prepared_overlap:
        prepare_overlap_task(case_path)
    case = load_case(case_path)
    provider, default = make_provider()
    model = os.environ.get("FORCHAT_MODEL") or default
    with cli_tools() if args.case in MCP_CASES else nullcontext(None) as tools:
        summary = evaluate_case(case, args.case, destination, provider, model, tools=tools,
                                repeats=args.repeat, baseline=load_baseline(args.baseline))
    result = {key: summary[key] for key in ("summary_path", "model", "passed", "total")}
    if args.prepared_analysis:
        result["prepared_analysis"] = True
    if args.prepared_revision:
        result["prepared_revision"] = True
    if args.prepared_overlap:
        result["prepared_overlap"] = True
    passed = summary["passed"] == summary["total"]
    if args.case in CLOSED_LOOPS:
        label, verify = CLOSED_LOOPS[args.case]
        runs = [verify(attempt, case, args.output / "generated" / f"author-{attempt['repeat']:03d}", provider, model)
                for attempt in summary["attempts"] if attempt["outcome"] == "passed"]
        passed = passed and all(row["accepted"] for row in runs)
        path = args.output.resolve() / "closed-loop.json"
        result.update({"accepted": passed, label: runs})
        write_json(path, result)
        result["closed_loop_path"] = str(path)
    print(json.dumps(result, ensure_ascii=False))
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
