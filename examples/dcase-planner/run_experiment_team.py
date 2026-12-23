"""Dispatch the real experimenter behind input and output handoff checks."""
from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path

from run_dispatch import bounded_trial_tools
from run_experiment import (
    BRIEF,
    CHECK,
    PLAN,
    RESULTS,
    SCENARIOS,
    TASK,
    WORKER,
    guard,
    measure,
    trial_scope,
)

from examples.fixture_handoff import FixtureCoordinatorProvider
from forchat.check_evidence import candidate_fingerprints
from forchat.checks import run_python_checks
from forchat.evaluation_artifacts import run_case_checks
from forchat.evaluation_cases import load_case, write_json
from forchat.evaluation_check_runs import grade_check_runs
from forchat.evaluation_cli import make_provider
from forchat.evaluation_evidence import delivery_checks
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.providers import FakeProvider, tool_chunks

ROOT_WORKER = "experiment_coordinator"
CHECK_SCOPE = {"checks": [CHECK], "candidate_files": RESULTS, "baseline_files": [PLAN]}


def replay(folder, case, provider, model, *, focused):
    root = folder / "workspace"
    shutil.copytree(case.seed, root)
    before = candidate_fingerprints(root, [row["path"] for row in case.fingerprint["seed"]["files"]])
    plan = json.loads((root / PLAN).read_text(encoding="utf-8"))
    pins = [{"path": path, "sha256": digest}
            for path, digest in {**plan["baseline"]["artifact_sha256"], **plan["baseline"]["input_sha256"]}.items()]
    changed = case.fixture.id.endswith("-changed")
    tools = bounded_trial_tools(plan)
    catalog = load_worker_catalog()
    task = TASK + " 报告时附 include_check_receipt=true。"
    if focused:
        catalog.entries[WORKER]["tools"] = ["read", "bash", "run_checks", "write_artifact", "report"]
        task = (
            "宿主已核对基线、输入和计划哈希。读取 experiment-plan.json 与 execution-request.json，"
            "顺序执行两条 argv，每条执行一次。非零退出时停止并保留实际结果。"
            "执行完成后按请求中的 check 调用 run_checks，把实际 JSON 写入唯一附件 experiment-result.json。"
            "报告引用两个结果文件和附件的实际路径，并附 include_check_receipt=true。"
        )
    workflow = WorkflowDef.from_dict({
        "name": "approved-experiment", "entry": ROOT_WORKER,
        "limits": {"shared_workspace": True, "max_workers": 2, "max_wall_seconds": 90},
        "workers": {
            ROOT_WORKER: {"role": "派发与核对试验交接。", "tools": ["spawn", "report"], "can_spawn": [WORKER]},
            WORKER: {"use": WORKER, "command_scope": trial_scope(plan), "require_checks": True, "check_scope": CHECK_SCOPE},
        },
    }, folder, known_tools=set(tools), worker_catalog=catalog)

    def respond(messages):
        replies = [row["content"] for row in messages if row["role"] == "tool"]
        if not replies:
            return tool_chunks([("spawn", {"template": WORKER, "task": task,
                                           "required_inputs": [*pins, BRIEF, PLAN], "required_outputs": RESULTS,
                                           "report_required_outputs": True, "wait": True,
                                           "paths": ["checks", *RESULTS]})])
        verdict = "PASS" if "status=done" in replies[-1] else "FAIL"
        return tool_chunks([("report", {"verdict": verdict, "summary": "已核对试验派发和交付"})])

    policy = Policy(root)

    def protect(name, raw, scope):
        return policy.check(name, raw, scope) or guard(name, raw, scope)

    runtime = Runtime(workflow, FixtureCoordinatorProvider(FakeProvider(respond), provider, ROOT_WORKER),
                      folder / "run", workspace=RunWorkspace.at(root), model=model, external_tools=tools, guard=protect)
    try:
        parent = runtime.start("Dispatch one experiment against the current pins.")
        children = [row for row in runtime.workers.values() if row.parent_id == parent.id]
        events = runtime.log.read()
        rejected = [{"reason": row["reason"], "path": row.get("path")} for row in events if row["type"] == "spawn_rejected"]
        if changed:
            actual_files = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()]
            verified = (not children and parent.report.verdict == "FAIL"
                        and rejected == [{"reason": "input_unavailable", "path": "out/model.json"}]
                        and set(actual_files) == set(before) and candidate_fingerprints(root, actual_files) == before)
            return {"verified": verified, "children": len(children), "rejections": rejected, "run": str(runtime.dir)}
        if len(children) != 1:
            return {"verified": False, "children": len(children), "rejections": rejected, "run": str(runtime.dir)}
        child, = children
        checks = run_case_checks(case.checks, root, 30, case.root, run_python_checks, run_dir=runtime.dir,
                                 events=events, worker_id=child.id, delivery=child.delivery)
        required = grade_check_runs(case.fixture.expected["required_check_runs"], case.seed, root,
                                    runtime.log.iter_events("tools"), child.id)
        final = child.report.to_dict()
        required += delivery_checks(case.fixture.expected, final, events, child.id)
        leaf_rounds = sum(row["type"] == "round_start" and row.get("worker_id") == child.id for row in events)
        compactions = sum(row["type"] == "context_compacted" and row.get("worker_id") == child.id for row in events)
        limits = case.fixture.expected["runtime_limits"]
        outcome = (child.status == "done" and parent.status == "done" and checks["status"] == "pass"
                   and all(row["status"] == "pass" for row in required)
                   and leaf_rounds <= limits["rounds"] and compactions <= limits["compactions"])
        result = measure({"fixture_id": case.fixture.id, "run_dir": str(runtime.dir), "worker": {"report": final},
                          "runtime": {"rounds": leaf_rounds}, "runtime_checks": required,
                          "outcome": "passed" if outcome else "failed", "wall_seconds": child.budget.spent_seconds})
        receipt = final.get("check_receipt") or {}
        result["verified"] = result["verified"] and receipt.get("candidate_files") == candidate_fingerprints(root, RESULTS)
        result.update(children=len(children), receipt=receipt, independent_checks=checks["status"],
                      report_corrections=sum(row["type"] == "report_correction_round" for row in events))
        return result
    finally:
        runtime.log.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evaluation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--focused", action="store_true", help="use the verified-input execution handoff")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    archive = args.evaluation.resolve().parent / "inputs"
    summary = json.loads(args.evaluation.read_text(encoding="utf-8"))
    cases = [load_case(archive / f"case-{index:03d}/case") for index in range(1, len(SCENARIOS) + 1)]
    for case, original in zip(cases, summary["fingerprints"]["cases"], strict=True):
        assert all(case.fingerprint[key] == original[key] for key in ("seed", "checks", "sha256", "checker_bundle"))
    provider, default = make_provider()
    model = os.environ.get("FORCHAT_MODEL") or default
    results = {name: replay(output / name, case, provider, model, focused=args.focused)
               for name, case in zip(SCENARIOS, cases, strict=True)}
    summary = {"model": model, "focused": args.focused, "results": results}
    write_json(output / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return int(not all(row["verified"] for row in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
