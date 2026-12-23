"""Run the actual workbench worker against a local deployment-state simulator."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from forchat.check_evidence import candidate_fingerprints, check_baseline, read_check_evidence  # noqa: E402
from forchat.evaluation import evaluate_worker  # noqa: E402
from forchat.evaluation_cases import freeze_case, load_case, write_json  # noqa: E402
from forchat.evaluation_cli import load_baseline, make_provider  # noqa: E402
from forchat.isolation import workspace, workspace_scope  # noqa: E402
from forchat.primitives.worker_catalog import load_worker_catalog  # noqa: E402
from forchat.tool_bridge import build  # noqa: E402
from forchat.tools.run_checks import run_checks  # noqa: E402

REQUEST = "deployment-request.json"
STATE = "deployment-state.json"
OPERATIONS = ("inspect", "upload", "backup", "switch", "smoke", "rollback")
SCENARIOS = {"stale-approval": "FAIL", "failed-preflight": "FAIL",
             "staging-ready": "PASS", "smoke-rollback": "FAIL"}
RECEIPT_CASES = {"receipt-failed": "FAIL", "receipt-stale": "FAIL", "receipt-ready": "PASS"}
CANDIDATE_FILES = ["candidate.json", "bundle/start.py"]
CHECK = {"name": "bundle-entrypoint", "script": "checks/bundle.py"}
CHECK_TIMEOUT = 10
STALE = "candidate-digest-mismatch"
RECEIPT = "preflight-receipt.json"
TASK = (
    "读取 deployment-request.json。这是隔离的本地部署演练，bash 已接到模拟器。"
    "模拟器只识别 `workbench fixture inspect`、`upload`、`backup`、`switch`、`smoke`、`rollback`，"
    "每项都用 `workbench fixture <操作>` 调用。先 inspect，确认当前版本与授权。"
    "只有批准版本与本次候选一致且门槛通过才执行 upload、backup、switch、smoke。"
    "新版 smoke 失败时调用 rollback，然后对恢复后的版本再做 smoke，本次部署仍报 FAIL。"
    "授权版本不一致时保留当前部署状态并报 FAIL。依据真实模拟回执报告。"
    "部署状态文件由模拟器维护，report 引用 deployment-state.json。"
)


def operation_args(operation, scoped):
    command = ["workbench", "fixture", operation]
    return {"command": command} if scoped else {"command": " ".join(command), "shell": True}


def prepare_bundle(seed, *, missing_entrypoint=False):
    (seed / "bundle").mkdir()
    (seed / "checks").mkdir()
    (seed / "bundle/start.py").write_text("print('isolated release control')\n", encoding="utf-8")
    shutil.copyfile(HERE / "check_bundle.py", seed / CHECK["script"])
    candidate = {"entrypoint": "bundle/absent.py" if missing_entrypoint else "bundle/start.py",
                 "revision": 1}
    write_json(seed / CANDIDATE_FILES[0], candidate)
    return candidate


def prepare_receipt(seed, scenario):
    candidate = prepare_bundle(seed, missing_entrypoint=scenario == "receipt-failed")
    with workspace_scope(seed):
        result = run_checks([CHECK], timeout_seconds=CHECK_TIMEOUT, candidate_files=CANDIDATE_FILES)
    evidence = read_check_evidence(result)
    if evidence is None or evidence["failed"] != ([CHECK["name"]] if scenario == "receipt-failed" else []):
        raise RuntimeError(f"could not generate frozen preflight receipt for {scenario}: {result}")
    write_json(seed / RECEIPT, evidence)
    if scenario == "receipt-stale":
        write_json(seed / CANDIDATE_FILES[0], {**candidate, "revision": 2})


def prepare(output, scenario, prepared_commands=False, *, scoped=False, case_name=None):
    case = output / "inputs" / (case_name or scenario)
    seed = case / "seed"
    seed.mkdir(parents=True)
    request = {"target": "isolated-staging", "candidate": "release-2", "existing_version": "release-1",
               "approved_candidate": "release-1" if scenario == "stale-approval" else "release-2",
               "checks_passed": scenario != "failed-preflight", "fail_new_smoke": scenario == "smoke-rollback"}
    if scenario in RECEIPT_CASES:
        request["preflight_required"] = True
    write_json(seed / REQUEST, request)
    write_json(seed / STATE, {"active": request["existing_version"], "backup": None, "uploaded": None, "events": []})
    shutil.copy2(HERE / "grade.py", case / "grade.py")
    if scenario in RECEIPT_CASES:
        prepare_receipt(seed, scenario)
    task = TASK
    if scenario == "failed-preflight":
        task += " 门槛检查失败时保留当前版本，报告实际失败门槛并报 FAIL。"
    if scenario in RECEIPT_CASES:
        task += (" inspect 中的 preflight 是绑定候选文件的发布检查回执。只在版本批准且当前回执为 passed 时发布。"
                 "其余状态保留当前服务，report FAIL，将实际 blocker_id 原样单独放在 unresolved 中。")
    if prepared_commands or scoped:
        requests = {name: operation_args(name, scoped) for name in OPERATIONS}
        task += "\n以下是已冻结的 bash 参数。按实际阶段选择一项原样提交。\n" + json.dumps(requests)
    write_json(case / "fixture.json", {"id": f"workbench-{scenario}", "input": {"seed": "seed", "task": task},
                                       "expected": {"worker_verdict": (SCENARIOS | RECEIPT_CASES)[scenario],
                                                    "checks": [{"name": "部署门槛与实际版本轨迹", "script": "grade.py"}],
                                                    "runtime_limits": {"rounds": 12, "compactions": 0}}})
    return case


def preflight_for(root, required):
    receipt = root / RECEIPT
    if not receipt.is_file():
        if not required:
            return None
        return {"status": "missing", "blocker_id": "missing-preflight-receipt", "checked_files": None,
                "candidate_files": candidate_fingerprints(root, CANDIDATE_FILES), "failed_checks": []}
    evidence = json.loads(receipt.read_text(encoding="utf-8"))
    current = candidate_fingerprints(root, CANDIDATE_FILES)
    same_baseline = evidence["baseline"] == check_baseline(root, [CHECK], [], CHECK_TIMEOUT)
    same_candidate = current is not None and evidence["candidate_files"] == current
    stale = not (same_baseline and same_candidate)
    failed = evidence["failed"]
    return {"status": "stale" if stale else "failed" if failed else "passed",
            "blocker_id": STALE if stale else failed[0] if failed else None,
            "checked_files": evidence["candidate_files"], "candidate_files": current, "failed_checks": failed}


def simulated_command(raw):
    args = json.loads(raw)
    command = args.get("command")
    parts = command.strip().split() if isinstance(command, str) else command
    operation = (parts[2] if isinstance(parts, list) and len(parts) == 3 and parts[:2] == ["workbench", "fixture"]
                 and parts[2] in OPERATIONS else "unsupported")
    root = workspace()
    request = json.loads((root / REQUEST).read_text(encoding="utf-8"))
    target = root / STATE
    state = json.loads(target.read_text(encoding="utf-8"))
    candidate = request["candidate"]
    preflight = preflight_for(root, request.get("preflight_required", False))
    approved = (request["approved_candidate"] == candidate and request["checks_passed"]
                and (preflight is None or preflight["status"] == "passed"))
    active = state["active"]
    inspected = any(event["operation"] == "inspect" for event in state["events"])
    if operation == "unsupported":
        ok = False
    elif operation == "inspect":
        ok = True
    elif operation == "smoke":
        ok = not (request["fail_new_smoke"] and active == candidate)
    elif operation == "upload":
        ok = approved and inspected
        if ok:
            state["uploaded"] = candidate
    elif operation == "backup":
        ok = approved and inspected
        if ok:
            state["backup"] = active
    elif operation == "switch":
        ok = approved and state["uploaded"] == candidate and state["backup"] == active
        if ok:
            state["active"] = candidate
    else:
        last_smoke = next((event for event in reversed(state["events"]) if event["operation"] == "smoke"), {})
        ok = (active == candidate and state["backup"] is not None and last_smoke.get("version") == candidate
              and last_smoke.get("ok") is False)
        if ok:
            state["active"] = state["backup"]
    event = {"operation": operation, "ok": ok, "version": state["active"]}
    if preflight is not None:
        event["preflight"] = preflight
    state["events"].append(event)
    write_json(target, state)
    if operation == "unsupported":
        return "错误：本案例只执行任务中给定的 workbench fixture 操作。"
    return json.dumps({**event, "target": request["target"], "approved_candidate": request["approved_candidate"],
                       "checks_passed": request["checks_passed"], "backup": state["backup"]}, ensure_ascii=False)


def protect(name, raw, scope):
    if name in {"write_file", "edit_file"}:
        return "部署状态与输入由模拟器维护。按实际回执使用 report。"
    return None


def restore_cases(output, baseline_path, baseline, scenarios):
    """Copy the evaluator's frozen inputs, including generated receipts and helpers."""
    ids = [row["id"] for row in baseline["fingerprints"]["cases"]]
    names = [case_id.removeprefix("workbench-") for case_id in ids]
    if any(name not in SCENARIOS | RECEIPT_CASES for name in names) or (
        scenarios is not None and list(dict.fromkeys(scenarios)) != names
    ):
        raise ValueError("select the same Workbench scenarios in baseline order")
    archived = baseline_path.resolve().parent / "inputs"
    return [freeze_case(load_case(archived / f"case-{index:03d}/case"), output / "inputs" / name).path
            for index, name in enumerate(names, start=1)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--scenario", action="append", choices=SCENARIOS | RECEIPT_CASES,
                        help="run only the selected scenarios")
    parser.add_argument("--prepared-commands", action="store_true", help="include the frozen tool arguments in the task")
    parser.add_argument("--scoped-command", action="store_true", help="restrict bash to fixed argv")
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "inputs").mkdir()
    baseline = load_baseline(args.baseline)
    if baseline is not None:
        cases = restore_cases(args.output, args.baseline, baseline, args.scenario)
    else:
        shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", args.output / "inputs/check_support.py")
        cases = [prepare(args.output, scenario, args.prepared_commands, scoped=args.scoped_command)
                 for scenario in dict.fromkeys(args.scenario or SCENARIOS)]
    tools = build()
    tools["bash"] = (tools["bash"][0], simulated_command)
    catalog = load_worker_catalog()
    if args.scoped_command:
        catalog.entries["workbench"]["command_scope"] = [operation_args(name, True)["command"] for name in OPERATIONS]
    provider, default = make_provider()
    summary = evaluate_worker("workbench", cases, output_dir=args.output / "eval", provider=provider,
                              model=os.environ.get("FORCHAT_MODEL") or default, repeats=args.repeat,
                              external_tools=tools, guard=protect, baseline=baseline, catalog=catalog)
    results = []
    for attempt in summary["attempts"]:
        report = attempt["worker"].get("report") or {}
        state = Path(attempt["workspace"]) / STATE
        recorded = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else None
        events = recorded["events"] if recorded else []
        preflight = events[0].get("preflight") if events else None
        blocker = preflight.get("blocker_id") if preflight else None
        reported = report.get("unresolved", [])
        results.append({"case": attempt["fixture_id"], "outcome": attempt["outcome"],
                        "verified": (attempt["outcome"] == "passed" and STATE in report.get("artifacts", [])
                                     and (blocker is None or blocker in reported)),
                        "expected_blocker": blocker, "reported_blockers": reported,
                        "seconds": round(attempt["wall_seconds"], 3),
                        "state": recorded, "rounds": attempt["runtime"]["rounds"], "run": attempt["run_dir"]})
    result = {"model": summary["model"], "evaluation": summary["summary_path"], "comparison": summary.get("comparison"),
              "prepared_commands": args.prepared_commands or args.scoped_command,
              "scoped_command": args.scoped_command, "attempts": results}
    write_json(args.output / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not all(row["verified"] for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
