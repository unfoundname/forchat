"""Validate per-goal observations in a report independently of dispatch mechanics."""
from .followup_scope import defer_unrelated, delivery_targets
from .runtime_acceptance import normalize_observation


def normalize_case_report(worker, args):
    results = args.get("case_results")
    if not isinstance(results, dict):
        return args
    normalized = {key: normalize_observation(value) for key, value in results.items()}
    if normalized != results:
        results = normalized
        args = {**args, "case_results": results}
    args = defer_unrelated(worker, args, _valid_state_observation)
    results = args["case_results"]
    states = delivery_targets(worker)
    if len(states) == 1 and results.keys() == {"status", "observation"} and not states & results.keys():
        return {**args, "case_results": {next(iter(states)): results}}
    if not states or not states < results.keys():
        return args
    extra = {name: row for name, row in results.items() if name not in states}
    evidence = args.get("evidence", [])
    if not isinstance(evidence, list) or any(
        not _valid_state_observation(row) or row["status"] != "passed" for row in extra.values()
    ):
        return args
    supplementary = [f"补充观察 {name}：{row['observation']}" for name, row in extra.items()]
    return {**args, "case_results": {name: row for name, row in results.items() if name in states},
            "evidence": [*evidence, *supplementary]}


def _valid_state_observation(row):
    return (isinstance(row, dict) and row.keys() == {"status", "observation"}
            and row["status"] in ("passed", "failed", "unverified")
            and isinstance(row["observation"], str) and bool(row["observation"].strip()))


def case_report_problem(worker, args, *, allow_incomplete=False, local_handoff=()):
    results = args.get("case_results")
    states = delivery_targets(worker)
    if results is None and (not states or args.get("verdict") != "PASS"):
        return None
    if not states:
        return "错误：本次派工未绑定状态键，请将实测结果写入 evidence。"
    if not isinstance(results, dict):
        return "错误：case_results 须为包含冻结状态键的对象：" + "、".join(sorted(states))
    missing = states - results.keys()
    extra = results.keys() - states
    if extra or missing and not (allow_incomplete and args.get("verdict") == "FAIL"):
        details = []
        if missing:
            details.append("缺少 " + "、".join(sorted(missing)))
        if extra:
            details.append("多填 " + "、".join(sorted(extra)))
        return ("错误：case_results 必须覆盖本轮的全部状态，逐项提交 status 和 observation。"
                + "；".join(details) + "。浏览器回执及额外场景写入 evidence。")
    for name, result in results.items():
        if not _valid_state_observation(result):
            return f"错误：{name} 缺少有效状态或实测记录。"
        if result["status"] == "unverified" and name in local_handoff:
            continue
        if result["status"] != "passed" and args.get("verdict") == "PASS":
            return f"错误：必验状态 {name} 尚未通过，不能签发 PASS。"
    return None
