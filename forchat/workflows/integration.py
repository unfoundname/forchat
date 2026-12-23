"""Handoff from isolated development checks to the current integrated candidate."""
from ..check_evidence import INTEGRATION_PREFIX
from ..primitives.check_receipt import check_receipt_view, check_scope_cases, report_state_names
from ..secrets_runtime import redact_secrets
from ..text import clip_text
from .candidate_verification import verification_leaf, verification_run
from .workflow_gates import deferred_acceptance, development_checks

INTEGRATION_FORMAT = INTEGRATION_PREFIX + '{"case":"验收项原名","entry":"实际入口","observed":"实测结果"}'


def integration_handoff_problem(runtime, worker, template, targets):
    if not targets:
        return ""
    if not development_checks(runtime.wf, template) or verification_leaf(worker):
        return "错误：仅开发子项可提交待联调目标，主控和独验须核对整合结果。"
    owner = runtime.workers.get(runtime._root_id)
    names = report_state_names(owner) if owner else set()
    if missing := targets.keys() - names:
        return ("错误：待联调目标不在主需求中，" + "、".join(sorted(missing))
                + "。请使用原名：" + "、".join(sorted(names)))
    return ""


def local_handoff_scope(runtime, worker, template, args):
    """Only covered fixture checks may leave a matching root observation pending."""
    required = args.get("integration_required")
    if not required or integration_handoff_problem(runtime, worker, template, required):
        return set()
    if not (worker.checks_passed and (receipt := check_receipt_view(worker))):
        return set()
    root = runtime.workers[runtime._root_id]
    local = check_scope_cases(worker.dispatch_preflight or {})
    upstream = check_scope_cases(root.dispatch_preflight or {})
    visual = {c["name"] for c in [*local, *upstream] if c.get("required_image")}
    return (required.keys() & covered_goals(receipt["checks"])) - visual


def top_level_owner(workers, child):
    """Use the same contact for follow-ups and recovery, including old partial trees."""
    owner = child
    seen = {child.id}
    while owner.parent_id is not None:
        parent = workers.get(owner.parent_id)
        if parent is None or parent.parent_id is None:
            break
        if parent.id in seen:
            return child
        owner = parent
        seen.add(owner.id)
    return owner


def case_owners(runtime, root):
    """Route a nested owner's issue through the direct child that can receive send."""
    names = report_state_names(root)
    owners: dict[str, dict[str, int]] = {name: {} for name in names}
    for child in list(runtime.workers.values()):
        if (not child.parent_id or verification_leaf(child)
                or not development_checks(runtime.wf, runtime.wf.workers[child.template])):
            continue
        owner = top_level_owner(runtime.workers, child)
        if owner.parent_id != root.id or owner.status == "killed":
            continue
        pending = child.report.integration_required if child.report else {}
        for name in names.intersection(report_state_names(child).union(pending)):
            owners[name][owner.id] = owner.delivery
    return owners


def carry_handoffs(runtime, worker, template, args):
    """Supplement the original owner's promise even when a follow-up omits it."""
    if worker.delivery <= 1 or not development_checks(runtime.wf, template) or verification_leaf(worker):
        return
    previous = {}
    for event in runtime.log.query(type="report", worker_id=worker.id):
        previous.update(event["report"].get("integration_required", {}))
    if previous:
        args["integration_required"] = {**previous, **args.get("integration_required", {})}


def integration_handoffs(runtime):
    gaps: dict[str, dict[str, str]] = {}
    for child in list(runtime.workers.values()):
        if child.report:
            for name, detail in child.report.integration_required.items():
                gaps.setdefault(name, {})[child.id] = detail
    return gaps


def integration_context(runtime, worker, *, omit=()):
    template = runtime.wf.workers[worker.template]
    if (not deferred_acceptance(runtime.wf) or verification_run(worker)
            or not (template.coordination_only or template.dispatch_acceptance == "review")):
        return ""
    notes = [f"「{name}」{wid} {text}" for name, gaps in integration_handoffs(runtime).items()
             for wid, text in gaps.items() if wid not in omit]
    if not notes:
        return ""
    return "当前候选需独立核对的联调交接\n" + clip_text(redact_secrets("\n".join(notes)), 2000, "联调交接")


def integration_targets(runtime, root, checks):
    """A suite can share a process. Its exit code alone cannot distinguish owners' goals."""
    names = [case["name"] for case in check_scope_cases(root.dispatch_preflight or {})
             if not case.get("required_image")]
    owners = case_owners(runtime, root)
    required = set(integration_handoffs(runtime))
    for check in checks:
        covers = check.get("covers", ())
        if len(covers) < 2:
            continue
        groups = {frozenset(owners[case]) for case in covers if owners.get(case)}
        if len(groups) > 1:
            required.update(covers)
    return {name: owners[name] for name in names if name in required}


def owner_contacts(owners):
    return "、".join(f"{wid} after_delivery={d}" for wid, d in owners.items())


def check_repair_notice(runtime, worker):
    """Use the last integrated attempt, never a prior delivery's failed assertion."""
    if worker.checks_passed is not False or not worker.check_scope:
        return ""
    checks = runtime.log.query(type="checks_result", worker_id=worker.id)
    if not checks or checks[-1].get("delivery") != worker.delivery:
        return ""
    last = checks[-1]
    if last.get("reason") == "integration_missing":
        return last["detail"]
    if last.get("reason") != "check_failed":
        return ""
    failed = set(last.get("failed_checks", ()))
    failed.update(i["name"] for i in last.get("items", ()) if i.get("status") == "fail")
    owners = case_owners(runtime, worker)
    affected = {}
    for spec in worker.check_scope["checks"]:
        label = spec.get("name") or spec["script"]
        if label in failed:
            for goal in spec.get("covers") or [label]:
                affected.update(owners.get(goal, {}))
    detail = clip_text(redact_secrets(last.get("detail", "")), 900, "检查失败")
    return ("整合检查未通过，核对失败断言，用 send 交给对应原负责人，合入后复跑原检查。"
            + owner_contacts(affected) + "\n" + detail)


def _missing_cases(runtime, worker, template, scope, observed):
    if not scope or not deferred_acceptance(runtime.wf):
        return {}
    if template.coordination_only:
        root = worker
    elif template.dispatch_acceptance == "review":
        root = runtime.workers.get(worker.parent_id)
    else:
        return {}
    if not root or verification_run(root):
        return {}
    return {name: owners for name, owners in integration_targets(runtime, root, scope["checks"]).items()
            if name not in observed}


def stale_integration_notice(runtime, worker):
    """A follow-up can disclose new obligations without changing a single file."""
    if not deferred_acceptance(getattr(runtime, "wf", None)) or not worker.check_receipt:
        return ""
    template = runtime.wf.workers[worker.template]
    # Earlier receipts only attest file identity. They may still cover local checks.
    observed = getattr(worker.check_receipt, "observed_cases", ())
    missing = _missing_cases(runtime, worker, template, worker.check_scope, observed)
    if not missing:
        return ""
    return (f"{worker.id} 的原回执未覆盖后来交回的联调要求 " + "、".join(missing)
            + "。请该实例核对真实入口并用 run_checks({}) 复测。")


def covered_goals(checks):
    names = set()
    for item in checks:
        if not isinstance(item, dict):
            return set()
        group = item.get("covers", [item.get("name") or item.get("script")])
        if not isinstance(group, list) or not all(isinstance(n, str) for n in group):
            return set()
        names.update(group)
    return names


def observed_goals(items):
    return {name for item in items or () for name in item.get("integration", {})}


def integration_problem(runtime, worker, template, scope, observed, *, partial=False):
    missing = _missing_cases(runtime, worker, template, scope, observed)
    if partial:
        selected = covered_goals(scope["checks"])
        missing = {key: owners for key, owners in missing.items() if key in selected}
    if not missing:
        return {}
    targets = []
    for name, owners in missing.items():
        labels = [c["script"] for c in scope["checks"] if name in (c.get("covers") or [c.get("name") or c["script"]])]
        targets.append(f"「{name}」{'、'.join(labels)} {owner_contacts(owners)}")
    action = ("把缺口交回主控。" if template.dispatch_acceptance == "review" else
              "用 send 让原负责人补足当前检查入口，合入后重跑。")
    detail = ("脚本退出码为 0，缺少逐项联调结果。" + action + "在实际入口断言成功后，每项在对应脚本标准输出单独打印一行 "
              + INTEGRATION_FORMAT
              + "\n" + "\n".join(targets))
    return {"reason": "integration_missing", "failed_checks": list(missing), "detail": redact_secrets(detail)}
