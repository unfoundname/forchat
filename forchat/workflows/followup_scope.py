"""Scope a repair receipt without changing the requirement or its final checks."""

from __future__ import annotations

import re

from ..primitives.check_receipt import report_state_names
from .candidate_verification import verification_leaf
from .workflow_gates import development_checks


def _legacy_selection(names, allowed, message, *, unfinished=()):
    """Resolve an original single goal or an explicit legacy reference before launch."""
    keys = (
        list(dict.fromkeys(re.findall(r'\{\s*"case"\s*:\s*"([^"]+)"', message)))
        if "FORCHAT_INTEGRATION=" in message
        else []
    )
    if keys and set(keys) <= allowed:
        return keys
    if len(names) == 1 and not keys and not unfinished:
        return list(names)
    if not keys:
        mentioned = [
            name
            for name in allowed
            if re.search(
                r"(?:^|[。！？!，\s,;；：:])(?:请)?(?:只|仅)?(?:复验|重验|验证|检查|修复|测|recheck|fix|test|verify)"
                r"\s*[`「“]?" + re.escape(name) + r"(?![a-zA-Z0-9_])",
                message,
                re.I,
            )
        ]
        if len(mentioned) == 1 and not any(
            re.search(r"(?<![a-zA-Z0-9_])" + re.escape(other) + r"(?![a-zA-Z0-9_])", message, re.I)
            for other in names - set(mentioned)
        ):
            return mentioned
        if not mentioned and unfinished:
            # The delivery names its outstanding work unambiguously. Never
            # broaden a previously narrowed repair to all of the owner's goals.
            return sorted(unfinished)
    raise ValueError(
        "请用 acceptance_cases 指定本次要改的目标，再发给同一负责人。原目标为 " + "、".join(sorted(names))
    )


def _original_goal(value, allowed):
    """A short, exact key in 'key: description' is safe only when unique."""
    if not isinstance(value, str) or value in allowed or not re.fullmatch(r"[\w.-]+", value):
        return value
    matches = [name for name in allowed if re.match(re.escape(value) + r"\s*[:：]\s*\S", name)]
    return matches[0] if len(matches) == 1 else value


def plan_followup(runtime, worker, sender, requested, message):
    """Only the owner can select an existing goal for a completed implementation."""
    template = runtime.wf.workers[worker.template]
    if not (
        worker.parent_id
        and sender == worker.parent_id
        and worker.report
        and development_checks(runtime.wf, template)
        and not verification_leaf(worker)
    ):
        if requested is not None:
            raise ValueError("只可给已交付的直属实现者指定追加验收项。独验仍须覆盖完整候选。")
        return None
    original = report_state_names(worker)
    allowed = original.copy()
    for ident in (worker.parent_id, runtime._root_id):
        if owner := runtime.workers.get(ident):
            allowed.update(report_state_names(owner))
    previous = worker.report
    if requested is None:
        if not original:
            return None
        unfinished = set()
        if previous.verdict != "PASS":
            active = delivery_targets(worker)
            if not previous.case_results:
                unfinished = active
            elif active <= previous.case_results.keys():
                unfinished = {n for n in active if previous.case_results[n].get("status") != "passed"}
        requested = _legacy_selection(original, allowed, message, unfinished=unfinished)
    elif isinstance(requested, list):
        requested = [_original_goal(name, allowed) for name in requested]
    if (
        not isinstance(requested, list)
        or not requested
        or not all(isinstance(name, str) and name in allowed for name in requested)
        or len(set(requested)) != len(requested)
    ):
        hint = "追加验收项须选用原需求名，不能重复。"
        if original:
            hint += "原负责人的验收项为 " + "、".join(sorted(original)) + "。"
            if len(original) == 1:
                hint += "只返修这项时可省略 acceptance_cases。"
        if allowed - original:
            hint += "上级另有 " + "、".join(sorted(allowed - original)) + "。"
        raise ValueError(hint)
    return {
        "delivery": worker.delivery + 1,
        "names": list(requested),
        "passed": sorted(name for name, row in previous.case_results.items() if row.get("status") == "passed"),
    }


def bind_followup(worker, scope):
    if scope["delivery"] != worker.delivery:
        raise ValueError("追加验收范围与本次交付轮次不符")
    worker.dispatch_preflight = {**(worker.dispatch_preflight or {}), "followup_scope": scope}
    names = "、".join(scope["names"])
    selection = "仅验收 " + names
    return (
        "本次为追加交付。" + selection + "。请用 run_checks 自测本次差分，按原名填写 case_results。"
        "旧回执不算本次证据。主控和独验仍须核对全部目标。"
    )


def _active(worker):
    scope = (getattr(worker, "dispatch_preflight", None) or {}).get("followup_scope")
    return scope if scope and scope["delivery"] == worker.delivery else None


def delivery_targets(worker):
    """An older, unscoped snapshot cannot grant a self-selected subset."""
    scope = _active(worker)
    if scope and scope["names"]:
        return set(scope["names"])
    return report_state_names(worker)


def defer_unrelated(worker, args, valid):
    """An unverified old item is a note, never evidence of this delivery passing."""
    scope = _active(worker)
    results = args.get("case_results")
    if not scope or args.get("verdict") != "PASS" or not isinstance(results, dict):
        return args
    postponed = {
        name
        for name, row in results.items()
        if name in scope["passed"]
        and name not in scope["names"]
        and valid(row)
        and row["status"] == "unverified"
    }
    evidence = args.get("evidence", [])
    if not postponed or not isinstance(evidence, list) or not (results.keys() - postponed):
        return args
    return {
        **args,
        "case_results": {k: v for k, v in results.items() if k not in postponed},
        "evidence": [
            *evidence,
            *(f"本轮未验 {k}（unverified）：{results[k]['observation']}" for k in sorted(postponed)),
        ],
    }


def previous_checks(worker):
    """Replay just named checks in an implementation follow-up. New scripts are supplied normally."""
    old = worker.check_scope
    scope = _active(worker)
    if not scope or not old or not scope["names"] or set(scope["names"]) == report_state_names(worker):
        return old
    desired = set(scope["names"])
    checks = [c for c in old["checks"] if desired.intersection(c.get("covers") or [c.get("name")])]
    covered = {name for c in checks for name in (c.get("covers") or [c.get("name")])}
    if desired - covered:
        raise ValueError("原自测入口没有标明本轮目标，请提交本次实际检查的 checks 和 candidate_files")
    return {**old, "checks": checks}


def delivery_images(worker):
    cases = (getattr(worker, "dispatch_preflight", None) or {}).get("acceptance_cases", [])
    scope = _active(worker)
    names = scope["names"] if scope else None
    return [c["required_image"] for c in cases if c.get("required_image") and (not names or c["name"] in names)]
