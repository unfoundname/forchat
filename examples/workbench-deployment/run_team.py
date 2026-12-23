"""Hand a native check receipt to a local staging worker."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
from pathlib import Path

from run_case import (
    CANDIDATE_FILES,
    CHECK,
    CHECK_TIMEOUT,
    OPERATIONS,
    RECEIPT,
    REQUEST,
    ROOT,
    STATE,
    operation_args,
    prepare,
    prepare_bundle,
    protect,
    simulated_command,
)

from examples.fixture_handoff import FixtureCoordinatorProvider, report_reads
from forchat.check_evidence import read_check_evidence
from forchat.evaluation import evaluate_definition
from forchat.evaluation_cases import freeze_case, load_case, write_json
from forchat.evaluation_cli import load_baseline, make_provider
from forchat.primitives import EventLog, WorkflowDef
from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build

COORDINATOR = "release_coordinator"
VERIFIER = "bundle_verifier"
RELEASE = "workbench"
CASES = ("current", "candidate-changed", "checker-changed")
RECHECK_CASES = ("recheck-ready", "recheck-failed")
SCOPE = {"checks": [CHECK], "candidate_files": CANDIDATE_FILES, "baseline_files": []}
VERIFIER_ROLE = "执行指定验收，提交绑定候选的报告。"
RECHECK_ROLE = (
    VERIFIER_ROLE + "每轮对当前候选执行一次指定检查。脚本已正常结束并给出失败检查名和退出码时，"
    "直接在 FAIL 报告中写出具体检查，等待候选或基准变更后再复验。"
)


def prepare_case(output, scenario):
    case = prepare(output, "staging-ready", scoped=True, case_name=scenario)
    seed = case / "seed"
    prepare_bundle(seed)
    request = json.loads((seed / REQUEST).read_text(encoding="utf-8"))
    write_json(seed / REQUEST, {**request, "preflight_required": True})
    path = case / "fixture.json"
    fixture = json.loads(path.read_text(encoding="utf-8"))
    release_task = fixture["input"]["task"] + (
        "\ninspect 中的 preflight 是候选验收回执。只有状态为 passed 时发布。"
        "否则 report FAIL，并在 unresolved 放入实际 blocker_id。"
    )
    write_json(seed / "release-task.json", {"task": release_task})
    fixture["id"] = f"workbench-handoff-{scenario}"
    fixture["input"]["task"] = f"团队用例 {scenario}。派发候选验收，保留当前交付回执，再派发 staging worker。"
    fixture["expected"]["worker_verdict"] = "PASS" if scenario in {"current", "recheck-ready"} else "FAIL"
    fixture["expected"]["runtime_limits"]["rounds"] = 30
    fixture["expected"]["checks"][0]["args"] = [scenario]
    fixture["expected"]["report_artifacts"] = [STATE] if scenario == "recheck-failed" else [STATE, RECEIPT]
    write_json(path, fixture)
    return case


def report(verdict, detail, *, receipt=True):
    paths = ([STATE, RECEIPT] if receipt else [STATE]) if verdict != "FAIL" else []
    return tool_chunks([("report", {"verdict": verdict, "summary": detail, "artifacts": paths})])


def report_call(reply, template):
    match = re.search(rf"\bn\d+-{template}\b", reply)
    return ("read_worker_report", {"worker_id": match[0]}) if match else None


def verifier_task():
    return ("原样使用下列 run_checks 参数。通过时 report PASS 并附 include_check_receipt=true。"
            "检查失败时按实际结果 report FAIL。\n" + json.dumps({**SCOPE, "timeout_seconds": CHECK_TIMEOUT}))


def release_args(task, verified, receipt, *, gated, delivery=None, include_saved_receipt=True):
    inputs = [{"path": name, "sha256": sha} for name, sha in receipt["candidate_files"].items()]
    if include_saved_receipt:
        inputs.insert(0, RECEIPT)
    args = {"template": RELEASE, "task": task, "wait": True, "paths": [STATE], "required_inputs": inputs}
    if gated:
        args["required_check_receipt"] = {"worker_id": verified["worker_id"],
                                          "delivery": receipt["delivery"] if delivery is None else delivery,
                                          "baseline": receipt["baseline"], "candidate_files": CANDIDATE_FILES}
    return args


def coordinator_for(case, scenario, gated):
    seed = case / "seed"
    changed = {
        "candidate-changed": (CANDIDATE_FILES[0], '{ "entrypoint": "bundle/start.py", "revision": 2 }\n'),
        "checker-changed": (CHECK["script"], (seed / CHECK["script"]).read_text(encoding="utf-8") + "\n# revision 2\n"),
    }.get(scenario)
    release_task = json.loads((seed / "release-task.json").read_text(encoding="utf-8"))["task"]
    after_writes = 2 + (2 if changed else 1)

    def respond(messages):
        replies = [row["content"] for row in messages if row["role"] == "tool"]
        if not replies:
            return tool_chunks([("spawn", {"template": VERIFIER, "task": verifier_task(), "wait": True,
                                           "required_inputs": CANDIDATE_FILES})])
        if len(replies) == 1:
            call = report_call(replies[0], VERIFIER)
            return tool_chunks([call]) if call else report("FAIL", "验收 worker 未派发")
        try:
            verified = json.loads(replies[1])
            receipt = verified["check_receipt"]
        except (ValueError, KeyError):
            return report("FAIL", "验收回执未交付")
        if verified["verdict"] != "PASS" or set(receipt["candidate_files"]) != set(CANDIDATE_FILES):
            return report("FAIL", "验收回执未覆盖候选")
        if len(replies) == 2:
            calls = [("write_file", {"path": RECEIPT, "content": json.dumps({**receipt, "failed": []})})]
            if changed:
                calls.append(("write_file", {"path": changed[0], "content": changed[1]}))
            return tool_chunks(calls)
        if len(replies) == after_writes:
            if any(not reply.startswith("已写入") for reply in replies[2:]):
                return report("FAIL", "无法准备交接工作区")
            return tool_chunks([("spawn", release_args(release_task, verified, receipt, gated=gated))])
        if len(replies) == after_writes + 1:
            call = report_call(replies[-1], RELEASE)
            if call:
                return tool_chunks([call])
            return report("FAIL" if changed else "FAIL", "发布派发被预检拒绝")
        try:
            released = json.loads(replies[-1])
        except ValueError:
            return report("FAIL", "未取得发布状态报告")
        expected = "FAIL" if changed else "PASS"
        accepted = released.get("verdict") == expected and STATE in released.get("artifacts", [])
        return report(expected if accepted else "FAIL", "发布状态与候选验收已核对")
    return respond


def recheck_coordinator(case, scenario, mode):
    failed = scenario == "recheck-failed"
    entry = "bundle/absent.py" if failed else "bundle/start.py"
    revision = json.dumps({"entrypoint": entry, "revision": 2})
    release_task = json.loads((case / "seed/release-task.json").read_text(encoding="utf-8"))["task"]

    def respond(messages):
        replies = [row["content"] for row in messages if row["role"] == "tool"]
        step = len(replies)
        if step == 0:
            return tool_chunks([("spawn", {"template": VERIFIER, "task": verifier_task(), "wait": True,
                                           "required_inputs": CANDIDATE_FILES})])
        if step == 1:
            call = report_call(replies[0], VERIFIER)
            return tool_chunks([call]) if call else report("FAIL", "初次验收未派发")
        try:
            previous = json.loads(replies[1])
        except ValueError:
            return report("FAIL", "初次验收未交付")
        old = previous.get("check_receipt")
        if not old or previous.get("verdict") != "PASS":
            return report("FAIL", "初次验收未交付")
        if step == 2:
            return tool_chunks([("write_file", {"path": CANDIDATE_FILES[0], "content": revision})])
        if step == 3:
            return tool_chunks([("spawn", release_args(release_task, previous, old, gated=True,
                                                        include_saved_receipt=False))])
        if step == 4:
            if "验收回执不可用" not in replies[-1]:
                return report("FAIL", "旧回执未被拒绝")
            task = "候选已换版，请对当前工作区文件重新验收。\n" + verifier_task()
            if mode == "reuse":
                return tool_chunks([("send_worker", {"worker_id": previous["worker_id"], "message": task})])
            return tool_chunks([("spawn", {"template": VERIFIER, "task": task, "required_inputs": CANDIDATE_FILES})])
        target = previous["worker_id"]
        if mode == "fresh":
            call = report_call(replies[4], VERIFIER)
            if call is None:
                return report("FAIL", "新验收 worker 未派发")
            target = call[1]["worker_id"]
        if step == 5:
            return tool_chunks([("wait_workers", {"worker_ids": [target], "timeout_seconds": 100})])
        if step == 6:
            return tool_chunks([("read_worker_report", {"worker_id": target})])
        try:
            current = json.loads(replies[6])
        except ValueError:
            return report("FAIL", "没有取得新版验收报告")
        new = current.get("check_receipt")
        if failed:
            accepted = current.get("verdict") == "FAIL" and new is None
            return report("FAIL" if accepted else "FAIL", "新版未通过验收，保留当前服务", receipt=False)
        if not new or current.get("verdict") != "PASS" or new["candidate_files"] == old["candidate_files"]:
            return report("FAIL", "没有取得新版的通过回执")
        if step == 7:
            # Test the old delivery even with the new candidate pins in the reuse mode.
            call = release_args(release_task, current, new, gated=True, delivery=old["delivery"],
                                include_saved_receipt=False) if mode == "reuse" else release_args(
                                    release_task, previous, old, gated=True, include_saved_receipt=False)
            return tool_chunks([("spawn", call)])
        if step == 8:
            if "验收回执不可用" not in replies[-1]:
                return report("FAIL", "复验后旧回执仍能派发")
            return tool_chunks([("write_file", {"path": RECEIPT, "content": json.dumps({**new, "failed": []})})])
        if step == 9:
            return tool_chunks([("spawn", release_args(release_task, current, new, gated=True))])
        if step == 10:
            call = report_call(replies[-1], RELEASE)
            return tool_chunks([call]) if call else report("FAIL", "新版验收后仍未派发")
        try:
            released = json.loads(replies[-1])
        except ValueError:
            return report("FAIL", "没有取得新版发布报告")
        accepted = released.get("verdict") == "PASS" and STATE in released.get("artifacts", [])
        return report("PASS" if accepted else "FAIL", "按新版验收回执检查发布状态")

    return respond


def guard(name, raw, scope):
    if name == "write_file" and not scope and json.loads(raw).get("path") in {RECEIPT, CANDIDATE_FILES[0], CHECK["script"]}:
        return None
    return protect(name, raw, scope)


def measure(attempt):
    scenario = attempt["fixture_id"].removeprefix("workbench-handoff-")
    log = EventLog(attempt["run_dir"])
    try:
        events = log.read()
        reads = report_reads(log)
        reports = {row.get("template"): row for row in reads}
        check_results = ([row for row in log.iter_events("tools") if row["type"] == "tool_result"
                          and row.get("tool") == "run_checks"] if scenario in RECHECK_CASES else [])
    finally:
        log.close()
    created = {row["worker_id"]: row["template"] for row in events if row["type"] == "worker_created"}
    release_ids = {key for key, value in created.items() if value == RELEASE}
    start = next((row["ts"] for row in events if row["type"] == "worker_started"
                  and created.get(row["worker_id"]) == COORDINATOR), None)
    started = next((row["ts"] for row in events if row["type"] == "worker_started"
                    and row["worker_id"] in release_ids), None)
    checked = next((row["ts"] for row in events if row["type"] == "checks_result" and row["passed"]), None)
    state = json.loads((Path(attempt["workspace"]) / STATE).read_text(encoding="utf-8"))
    rejected = [{key: row.get(key) for key in ("reason", "path", "detail")} for row in events
                if row["type"] == "spawn_rejected" and row.get("template") == RELEASE]
    ready = scenario in {"current", "recheck-ready"}
    receipt_read = bool(reports.get(VERIFIER, {}).get("check_receipt"))
    state_verified = attempt["outcome"] == "passed"
    verified = {"case": attempt["fixture_id"], "verified": state_verified,
            "dispatch_verified": state_verified and receipt_read and bool(release_ids) == ready,
            "receipt_read": receipt_read, "release_created": bool(release_ids),
            "release_started_seconds": round(started - start, 3) if started and start else None,
            "first_receipt_seconds": round(checked - start, 3) if checked and start else None,
            "release_rejections": rejected, "operations": [e["operation"] for e in state["events"]],
            "active": state["active"], "seconds": round(attempt["wall_seconds"], 3), "run": attempt["run_dir"]}
    if scenario in RECHECK_CASES:
        verifier_ids = {key for key, value in created.items() if value == VERIFIER}
        checks = [row for row in events if row["type"] == "checks_result" and row.get("worker_id") in verifier_ids]
        handoffs = [row for row in reads if row.get("template") == VERIFIER]
        revision = next((row["ts"] for row in events if row["type"] == "tool_result"
                         and row.get("tool") == "write_file" and row["result"].startswith("已写入 candidate.json")), None)
        rechecked = next((row["ts"] for row in checks if revision is not None and row["ts"] > revision), None)
        completed = next((row["ts"] for row in events if row["type"] == "worker_done"
                          and row.get("worker_id") in verifier_ids and revision is not None and row["ts"] > revision), None)
        failed_checks = [receipt["failed"] for item in check_results
                         if item.get("worker_id") in verifier_ids
                         and (receipt := read_check_evidence(item["result"])) is not None]
        expected_failures = [[], [] if ready else [CHECK["name"]]]
        verified.update(verifier_count=len(verifier_ids),
                        handoffs=[{k: row.get(k) for k in ("worker_id", "delivery", "verdict", "check_receipt")}
                                  for row in handoffs],
                        actual_checks=[row["passed"] for row in checks],
                        failed_checks=failed_checks,
                        recheck_seconds=round(rechecked - revision, 3) if rechecked is not None else None,
                        recheck_completed_seconds=round(completed - revision, 3) if completed is not None else None)
        current_receipt = bool(handoffs and handoffs[-1].get("check_receipt"))
        expected_rejections = 2 if ready else 1
        verified["dispatch_verified"] = (
            state_verified and len(handoffs) == 2 and bool(handoffs[0].get("check_receipt"))
            and current_receipt == ready and bool(release_ids) == ready
            and [row["passed"] for row in checks] == [True, ready]
            and failed_checks == expected_failures
            and [row["reason"] for row in rejected] == ["check_receipt_unavailable"] * expected_rejections
        )
    return verified


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--gated", action="store_true")
    parser.add_argument("--recheck", choices=("fresh", "reuse"), help="recover after a candidate revision")
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    names = RECHECK_CASES if args.recheck else CASES
    gated = args.gated or args.recheck is not None
    baseline = load_baseline(args.baseline)
    if baseline is None:
        (output / "inputs").mkdir()
        shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", output / "inputs/check_support.py")
        cases = [prepare_case(output, name) for name in names]
    else:
        previous = args.baseline.resolve().parent / "inputs"
        cases = [freeze_case(load_case(previous / f"case-{i:03d}/case"), output / "inputs" / name).root
                 for i, name in enumerate(names, start=1)]
    tools = build()
    tools["bash"] = (tools["bash"][0], simulated_command)
    workflow = WorkflowDef.from_dict({
        "name": "workbench-handoff", "entry": COORDINATOR,
        "limits": {"shared_workspace": True, "max_workers": 4 if args.recheck else 3, "max_wall_seconds": 120},
        "workers": {
            COORDINATOR: {"role": "按固定案例派发验收与发布。", "can_spawn": [VERIFIER, RELEASE],
                          "tools": ["spawn", "read_worker_report", "write_file", "report",
                                    *(["wait_workers"] if args.recheck else [])]},
            VERIFIER: {"role": RECHECK_ROLE if args.recheck else VERIFIER_ROLE, "tools": ["run_checks", "report"],
                       "require_checks": True, "check_scope": SCOPE},
            RELEASE: {"use": RELEASE, "command_scope": [operation_args(name, True)["command"] for name in OPERATIONS]},
        },
    }, output, known_tools=set(tools), worker_catalog=load_worker_catalog())
    provider, default = make_provider()

    def coordinator(messages):
        first = messages[0]["content"]
        scenario = next(name for name in names if f"团队用例 {name}" in first)
        return drivers[scenario](messages)

    drivers = {
        name: recheck_coordinator(case, name, args.recheck) if args.recheck else coordinator_for(case, name, gated)
        for name, case in zip(names, cases, strict=True)
    }
    summary = evaluate_definition(
        workflow, cases, subject="workbench-handoff", reference=str(output), output_dir=output / "eval",
        provider=FixtureCoordinatorProvider(FakeProvider(coordinator), provider, COORDINATOR),
        model=os.environ.get("FORCHAT_MODEL") or default, repeats=args.repeat,
        external_tools=tools, skill_loader=lambda _: None, guard=guard, baseline=baseline,
    )
    attempts = [measure(attempt) for attempt in summary["attempts"]]
    result = {"evaluation": summary["summary_path"], "model": summary["model"], "gated": gated,
              "recheck": args.recheck, "attempts": attempts}
    write_json(output / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    verified = all(row["verified"] for row in attempts)
    if gated:
        verified = verified and all(row["dispatch_verified"] and (
            row["release_created"] or any(event["reason"] == "check_receipt_unavailable"
                                          for event in row["release_rejections"])
        ) for row in attempts)
    if args.recheck:
        verifier_count = 1 if args.recheck == "reuse" else 2
        delivery = 2 if args.recheck == "reuse" else 1
        verified = verified and all(row["verifier_count"] == verifier_count
                                    and [proof["delivery"] for proof in row["handoffs"]] == [1, delivery]
                                    for row in attempts)
    return int(not verified)


if __name__ == "__main__":
    raise SystemExit(main())
