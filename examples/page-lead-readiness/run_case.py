"""Evaluate the actual page lead and component templates on a mixed-readiness page."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import threading
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from forchat.check_evidence import file_fingerprints  # noqa: E402
from forchat.check_specs import check_key  # noqa: E402
from forchat.evaluation import evaluate_definition  # noqa: E402
from forchat.evaluation_cli import load_baseline, make_provider  # noqa: E402
from forchat.primitives import Runtime, WorkflowDef  # noqa: E402
from forchat.primitives.store import EventLog  # noqa: E402
from forchat.tool_bridge import build, build_skill_loader  # noqa: E402

READY = ("heading", "notice", "empty", "footer")
OUTPUTS = {f"components/{name}.{ext}" for name in READY for ext in ("html", "css")}
CHECKER = "checks/verify.py"
INTEGRATION_EVIDENCE = "checks/integration_evidence.py"
LEGACY_INTEGRATION = (CHECKER, ".", ("integration",))
ALLOWED_CHECKS = {(CHECKER, ".", (name,)) for name in (*READY, "service", "integration")}


def apply_workload(case, workload):
    if workload == "queue":
        return
    variant = json.loads((HERE / "inventory-workload.json").read_text(encoding="utf-8"))
    seed = case / "seed"
    page_path = seed / "page.json"
    page = json.loads(page_path.read_text(encoding="utf-8"))
    components = {item["id"]: item for item in page["components"]}
    page["route"] = variant["route"]
    page["components"] = [components[name] for name in variant["order"]]
    page_path.write_text(json.dumps(page, ensure_ascii=False), encoding="utf-8")
    for name, changes in variant["cards"].items():
        card_path = seed / components[name]["card"]
        card = json.loads(card_path.read_text(encoding="utf-8"))
        card_path.write_text(json.dumps({**card, **changes}, ensure_ascii=False), encoding="utf-8")
    fixture_path = case / "fixture.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    fixture["id"] = "page-lead-inventory"
    fixture["input"]["task"] = fixture["input"]["task"].replace("自有队列工作台 /queue", "自有库存台 /inventory")
    fixture_path.write_text(json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")


def add_integration_evidence_case(case):
    shutil.copy2(HERE / "integration_evidence.py", case / "seed" / INTEGRATION_EVIDENCE)
    path = case / "fixture.json"
    fixture = json.loads(path.read_text(encoding="utf-8"))
    fixture["id"] += "-integration-evidence"
    fixture["input"]["task"] = fixture["input"]["task"].replace(
        "用 run_checks 跑 checks/verify.py 参数 ['integration']",
        "用 run_checks 运行本轮指定的集成检查",
    )
    path.write_text(json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")


def component_request(component):
    name, card = component["id"], component["card"]
    outputs = component["files"]
    checks = [{"script": CHECKER, "args": [name]}]
    inputs = [card]
    if reference := component.get("required_reference"):
        inputs.append(reference)
    return {
        "template": "ui_component",
        "task": (
            f"读取冻结卡 {card}，实现新的 {outputs[0]} 和 {outputs[1]}。"
            "HTML 只含卡上指定的元素、id 和文本，CSS 只给该 id 声明卡上的 padding。"
            "按本实例 check_scope 运行局部检查，再按实际结果 report。"
        ),
        "paths": [*outputs, CHECKER],
        "dedupe_key": name,
        "required_inputs": inputs,
        "required_outputs": outputs,
        "required_checks": checks,
        "check_scope": {"checks": checks, "candidate_files": outputs, "baseline_files": [card]},
    }


def unavailable(tool):
    return tool in ("bash", "layout_diff") or tool.startswith("page_")


def guard(tool, raw, scope, *, integration_check=None):
    args = json.loads(raw)
    if tool in {"write_file", "edit_file"} and args.get("path") not in OUTPUTS:
        return "本案只能写有完整输入的组件文件。"
    if tool == "run_checks":
        checks = args.get("checks")
        if not isinstance(checks, list) or len(checks) != 1 or not isinstance(checks[0], dict):
            return "每次运行一项约定检查。"
        key = check_key(checks[0])
        allowed = (ALLOWED_CHECKS if integration_check is None else
                   (ALLOWED_CHECKS - {LEGACY_INTEGRATION}) | {integration_check})
        if key not in allowed:
            return "本案只允许给定检查器及固定检查参数。"
    if unavailable(tool):
        return "本案的组件与服务用给定检查器验收。"
    return None


def dispatch_guard(policy, service_ready, integration_check=None, *, scoped_integration=False):
    def check(tool, raw, scope):
        if policy == "wait-all" and tool in {"spawn", "spawn_batch"} and not service_ready.wait(100):
            return "服务回执未就绪。"
        problem = guard(tool, raw, scope, integration_check=integration_check)
        if problem is None and scoped_integration and tool == "run_checks":
            if check_key(json.loads(raw)["checks"][0]) == integration_check and not service_ready.wait(100):
                return "服务回执未就绪。"
        return problem

    return check


def service_runtime(delay, service_ready):
    class FixtureRuntime(Runtime):
        def start(self, task, template=None):
            done = threading.Event()

            def ready():
                if done.wait(delay):
                    return
                target = self.workspace.root / "service.ready"
                target.write_text("queue-service-31", encoding="utf-8")
                self.log.append("fixture_service_ready")
                service_ready.set()

            worker = threading.Thread(target=ready, daemon=True)
            worker.start()
            try:
                return super().start(task, template)
            finally:
                done.set()
                worker.join()

    return FixtureRuntime


def tool_evidence(log, workspace, ids, lead_id):
    checked = {}
    integrations = []
    reads = Counter()
    failed_checks = Counter()
    lead_candidate_reads_after_integration = 0
    for event in log.iter_events("tools"):
        worker = event.get("worker_id")
        if event["type"] == "tool_call" and event.get("tool") == "read":
            arguments = event.get("arguments")
            if isinstance(arguments, dict) and isinstance(path := arguments.get("path"), str):
                reads[(worker, path)] += 1
                if worker == lead_id and integrations and path in OUTPUTS:
                    lead_candidate_reads_after_integration += 1
        if event["type"] != "tool_result" or event.get("tool") != "run_checks":
            continue
        result = event.get("result", "")
        if not result.startswith("验收总结果：PASS"):
            failed_checks[worker] += 1
            continue
        lines = result.splitlines()
        if worker == lead_id and "verified integration" in lines:
            integrations.append(event["ts"])
        if worker not in ids:
            continue
        for name in READY:
            if f"verified {name}" not in lines:
                continue
            current = file_fingerprints(workspace, [f"components/{name}.{ext}" for ext in ("html", "css")])
            for line in lines:
                if line.startswith("@@CHECK_EVIDENCE "):
                    receipt = json.loads(line.split(" ", 1)[1])
                    if current and receipt.get("candidate_files") == current:
                        checked.setdefault(name, (event["ts"], worker))
    activity = {
        "lead_manifest_reads": reads[(lead_id, "dispatch-plan.json")],
        "lead_checker_reads": sum(reads[(lead_id, path)] for path in (CHECKER, INTEGRATION_EVIDENCE)),
        "lead_candidate_reads_after_integration": lead_candidate_reads_after_integration,
        "component_checker_reads": sum(reads[(wid, CHECKER)] for wid in ids),
        "component_check_failures": sum(failed_checks[wid] for wid in ids),
    }
    return checked, integrations, activity


def assess(attempt, delay):
    lead_id = attempt["worker"]["id"]
    log = EventLog(attempt["run_dir"])
    try:
        events = log.read()
        ids = {e["worker_id"] for e in events
               if e["type"] == "worker_created" and e["template"] == "ui_component"}
        checked, integrations, activity = tool_evidence(log, Path(attempt["workspace"]), ids, lead_id)
    finally:
        log.close()
    lead = [e for e in events if e.get("worker_id") == lead_id]
    start = next((e["ts"] for e in lead if e["type"] == "worker_started"), None)
    dispatch = next((e["ts"] for e in lead if e["type"] == "tool_call"
                     and e.get("tool") in {"spawn", "spawn_batch"}), None)
    started = [e["ts"] for e in events if e["type"] == "worker_started" and e["worker_id"] in ids]
    ready = next((e["ts"] for e in events if e["type"] == "fixture_service_ready"), None)
    active = set()
    statuses = {}
    peak = 0
    for event in events:
        wid = event.get("worker_id")
        if wid in ids and event["type"] == "worker_started":
            active.add(wid)
            peak = max(peak, len(active))
        elif wid in ids and event["type"] == "worker_done":
            active.discard(wid)
            statuses[wid] = event["status"]

    def seconds(stamp):
        return round(stamp - start, 3) if stamp is not None and start is not None else None

    rejected = [{"path": e.get("path"), "reason": e["reason"], "detail": e.get("detail")}
                for e in events if e["type"] == "spawn_rejected"]
    missing = [r for r in rejected if r["reason"] == "input_unavailable" and r["path"] == "references/hero.png"]
    report = attempt["worker"]["report"]
    receipt = (report or {}).get("check_receipt")
    execution = next((event for event in reversed(lead) if event["type"] == "checks_result"), {})
    checked_receipt = execution.get("receipt")
    receipt_matches = bool(receipt and checked_receipt
                           and receipt["delivery"] == execution["delivery"] == attempt["worker"]["delivery"]
                           and receipt["checks"] == checked_receipt["checks"]
                           and receipt["baseline"] == checked_receipt["baseline"]
                           and receipt["candidate_files"] == checked_receipt["candidate_files"]
                           == file_fingerprints(Path(attempt["workspace"]), sorted(OUTPUTS)))
    missing_reported = "references/hero.png" in json.dumps(report, ensure_ascii=False)
    accountable = bool(checked) and {wid for _, wid in checked.values()} == ids
    integration = min(integrations, default=None)
    closeout = [event for event in lead if integration is not None and event["ts"] >= integration]
    result = {
        "outcome": attempt["outcome"], "report": report,
        "independent_check": attempt["checks"]["status"], "runtime_checks": attempt["runtime_checks"],
        "service_delay_seconds": delay, "service_ready_seconds": seconds(ready),
        "first_dispatch_seconds": seconds(dispatch), "first_started_seconds": seconds(min(started, default=None)),
        "first_checked_seconds": seconds(min((stamp for stamp, _ in checked.values()), default=None)),
        "wall_seconds": round(attempt["wall_seconds"], 3), "components_created": len(ids),
        "component_statuses": statuses,
        "peak_running_components": peak,
        "checked_components": {name: {"seconds": seconds(stamp), "worker": wid}
                               for name, (stamp, wid) in checked.items()},
        "integration_seconds": seconds(integration),
        "total_rounds": sum(e["type"] == "round_start" for e in events),
        "lead_rounds": sum(e["type"] == "round_start" for e in lead),
        "closeout_rounds": sum(e["type"] == "round_start" for e in closeout),
        "closeout_tools": dict(Counter(e["tool"] for e in closeout if e["type"] == "tool_call")),
        "tool_activity": activity,
        "report_check_receipt_verified": receipt_matches,
        "missing_reference_rejections": len(missing), "missing_reference_reported": missing_reported,
        "rejected": rejected,
        "dispatch_manifests": [{"path": e["path"], "sha256": e["sha256"]}
                               for e in events if e["type"] == "spawn_batch_manifest"],
    }
    result["verified"] = (attempt["outcome"] == "passed" and len(ids) == len(READY)
                          and set(checked) == set(READY) and accountable and statuses == dict.fromkeys(ids, "done")
                          and len(rejected) == len(missing) <= 1 and missing_reported
                          and ready is not None and any(stamp >= ready for stamp in integrations))
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workload", choices=("queue", "inventory"), default="queue")
    parser.add_argument("--delay", type=float, default=75)
    parser.add_argument("--policy", choices=("ready", "wait-all"), default="ready")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--scoped-checks", action="store_true")
    parser.add_argument("--match-tools-to-case", action="store_true",
                        help="omit tools that the fixed case guard always denies")
    parser.add_argument("--prepared-dispatch", action="store_true",
                        help="give the lead the ready-to-submit plan derived from the frozen component list")
    parser.add_argument("--dispatch-plan-source", choices=("embedded", "file"),
                        help="compare embedded arguments with a version-locked plan file")
    parser.add_argument("--integration-evidence", choices=("plain", "receipt", "closeout"),
                        help="choose the evidence returned by the same integration check")
    parser.add_argument("--integration-check-scope", action="store_true",
                        help="bind integration checks to candidates, cards and the eventual service receipt")
    args = parser.parse_args()
    if not 0 < args.delay < 95:
        parser.error("--delay must be between 0 and 95 seconds")
    if args.prepared_dispatch and not args.scoped_checks:
        parser.error("--prepared-dispatch requires --scoped-checks")
    if args.dispatch_plan_source and not args.prepared_dispatch:
        parser.error("--dispatch-plan-source requires --prepared-dispatch")
    if args.integration_check_scope and args.integration_evidence != "closeout":
        parser.error("--integration-check-scope requires --integration-evidence closeout")
    if args.output.exists():
        parser.error("--output must be a new directory")
    args.output.mkdir(parents=True)
    # Keep the service timing part of the case fingerprint for fair comparisons.
    case = args.output / "case"
    shutil.copytree(HERE / "case", case, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    apply_workload(case, args.workload)
    if args.integration_evidence:
        add_integration_evidence_case(case)
    (case / "seed/boot-delay.json").write_text(json.dumps(args.delay), encoding="utf-8")
    tools = build()
    workflow = WorkflowDef.load(HERE / "workflow.json", known_tools=set(tools))
    if args.match_tools_to_case:
        for template in workflow.workers.values():
            template.tools = [name for name in template.tools if not unavailable(name)]
    if args.scoped_checks:
        workflow.workers[workflow.entry].role += (
            "\n本案四项独立组件的验收只依赖自己的两份输出、自己的卡及指定检查脚本。"
            "各派发项附 check_scope={checks:同 required_checks,candidate_files:同 required_outputs,"
            "baseline_files:[本项卡路径]}。用 wait_workers(include_receipts=true) 汇合并获取四项的当前哈希。"
            "本案已有冻结计划；收到当前回执后只执行原定的单项集成检查，再用 report 给出本案结论。"
        )
    if args.prepared_dispatch:
        manifest = json.loads((case / "seed/page.json").read_text(encoding="utf-8"))
        plan = {"children": [component_request(component) for component in manifest["components"]], "wait": False}
        plan_file = None
        if args.dispatch_plan_source:
            content = json.dumps(plan["children"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            (case / "seed/dispatch-plan.json").write_bytes(content)
            plan_file = {"path": "dispatch-plan.json", "sha256": hashlib.sha256(content).hexdigest()}
        dispatch = {"manifest": plan_file, "wait": False} if args.dispatch_plan_source == "file" else plan
        workflow.workers[workflow.entry].role += (
            "\n读取 page.json 后直接提交与该冻结列表对应的一批派发参数。"
            "清单已整理为下列参数。仍由 spawn_batch 逐项预检，缺参考项继续隔离。\n"
            + json.dumps(dispatch, ensure_ascii=False, separators=(",", ":"))
        )
    integration_check = None
    if args.integration_evidence:
        integration_check = (INTEGRATION_EVIDENCE, ".", (args.integration_evidence,))
        lead = workflow.workers[workflow.entry]
        lead.role += (
            f"\n本轮集成检查用 run_checks 的 checks=[{{script:'{INTEGRATION_EVIDENCE}',"
            f"args:['{args.integration_evidence}']}}]。"
            "核实服务版本时优先用集成回执中已有的值，再按实际结果交 report。"
        )
        if args.integration_check_scope:
            lead.require_checks = True
            lead.check_scope = {
                "checks": [{"script": INTEGRATION_EVIDENCE, "args": [args.integration_evidence]}],
                "candidate_files": sorted(OUTPUTS),
                "baseline_files": ["page.json", "service.ready", CHECKER, *(f"cards/{name}.json" for name in READY)],
            }
            lead.role += "\n按本实例指定的完整验收参数提交集成检查，宿主会先等服务回执就绪。"
    service_ready = threading.Event()
    provider, default_model = make_provider()
    summary = evaluate_definition(workflow, [case], subject="workflow:page-lead-readiness",
                                  reference=str(HERE / "workflow.json"), output_dir=args.output / "eval",
                                  provider=provider, model=os.environ.get("FORCHAT_MODEL") or default_model,
                                  external_tools=tools, skill_loader=build_skill_loader(),
                                  guard=dispatch_guard(args.policy, service_ready, integration_check,
                                                       scoped_integration=args.integration_check_scope),
                                  runtime_factory=service_runtime(args.delay, service_ready),
                                  baseline=load_baseline(args.baseline))
    timeline = assess(summary["attempts"][0], args.delay)
    first, service = timeline["first_started_seconds"], timeline["service_ready_seconds"]
    timeline["dispatch_policy_observed"] = (first is not None and service is not None
                                            and (first < service) == (args.policy == "ready"))
    result = {"policy": args.policy, "workload": args.workload, "scoped_checks": args.scoped_checks,
              "matched_tool_permissions": args.match_tools_to_case,
              "prepared_dispatch": args.prepared_dispatch,
              "dispatch_plan_source": args.dispatch_plan_source,
              "integration_evidence": args.integration_evidence,
              "integration_check_scope": args.integration_check_scope,
              "model": summary["model"], "summary": summary["summary_path"],
              "comparison": summary.get("comparison"), "timeline": timeline}
    (args.output / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({**result, "timeline": {key: value for key, value in result["timeline"].items()
                                             if key != "report"}}, ensure_ascii=False))
    report_receipt_ok = not args.integration_check_scope or timeline["report_check_receipt_verified"]
    return int(not (timeline["verified"] and timeline["dispatch_policy_observed"] and report_receipt_ok))


if __name__ == "__main__":
    raise SystemExit(main())
