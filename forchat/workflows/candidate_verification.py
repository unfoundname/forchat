"""Keep checks of an existing candidate on one checkout, then use the normal review gate."""
from __future__ import annotations

from .workflow_gates import deferred_acceptance


def verification_run(worker):
    return bool((getattr(worker, "dispatch_preflight", None) or {}).get("verify_existing"))


def verification_leaf(worker):
    binding = getattr(worker, "dispatch_preflight", None) or {}
    return bool(binding.get("recheck_of") or binding.get("verify_existing") and binding.get("slice_checkout"))


def preparation_request():
    """Give preparatory evidence a local criterion independent of the product criteria."""
    return {"task":"为同版候选准备隔离环境与缺少的可复跑检查入口。只验证准备工作，整合验收由上级和独验各自完成。",
            "acceptance_cases":[{"name":"隔离准备", "setup":"从派发提交在本工作树准备运行环境。",
                                 "expected":"按要求验证干净构建，交回实际检查入口、必要的临时脚本和本树通过回执。"}]}


def verification_request(runtime, worker, template, args, children, assignments):
    """Only the initial coordinator batch selects the mode. Legacy plans still develop."""
    if "mode" not in args:
        return False
    if worker.parent_id or not template.coordination_only or not deferred_acceptance(runtime.wf):
        raise ValueError("仅主控首次派工可选择 mode，后续沿用本轮范围。")
    mode = args["mode"]
    if mode not in ("develop", "verify"):
        raise ValueError("mode 必须是 develop 或 verify")
    if verification_run(worker) or (worker.dispatch_preflight or {}).get("acceptance_cases"):
        if (mode == "verify") != verification_run(worker):
            raise ValueError("首次派工已固定 mode，不能切换开发和复验。")
        return verification_run(worker)
    if mode == "develop":
        return False
    # A roster is a set of choices. single_probe still issues one read-only assignment.
    if (not assignments or args.get("from_commit") or any(
            not isinstance(item, dict) or item.get("template") not in assignments for item in children)):
        raise ValueError("原候选复验先派一个隔离核验任务。正式独验由宿主在整合检查通过后派发。")
    return True


def single_probe(items):
    """Combine over-split verification requests without dropping distinct checks or constraints."""
    tasks: list[str] = []
    goals: dict[str, dict] = {}
    for item in items:
        if set(item) - {"task","template","acceptance_cases","dedupe_key"}:
            raise ValueError("复验只需 task 和验收目标，在同一工作树取证。")
        text = item.get("task")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("请说明复验任务 task")
        if text.strip() not in tasks:
            tasks.append(text.strip())
        for case in item["acceptance_cases"]:
            if not isinstance(case, dict) or not isinstance(case.get("name"), str):
                raise ValueError("复验目标须有名称")
            if goals.setdefault(case["name"], case) != case:
                raise ValueError("同名复验目标有不同预期，请把不同状态分别命名。")
    return {"template": items[0]["template"], "task": "\n".join(tasks),
            "dedupe_key":"隔离核验", "acceptance_cases":list(goals.values())}


def existing_owner(runtime, worker, template, requested):
    """Idempotent even for a reworded task, after recovery or via a raw spawn call."""
    if verification_leaf(worker):
        return "错误：复验由本人核验，不能再派下级。请交回本树的实测回执。", None
    if not verification_run(worker):
        return None
    review = template.required_review
    with runtime._lock:
        children = [w for w in runtime.workers.values() if w.parent_id == worker.id]
        reviewer = next((w for w in reversed(children) if w.template == review), None)
        if requested == review and not reviewer:
            return None  # The normal readiness and scope gates still apply.
        child = reviewer or next((w for w in reversed(children) if verification_run(w)), None)
        if child is None:
            return "错误：原候选复验不能追加实现任务。", None
        work = (child.dispatch_preflight or {}).get("work_id")
        runtime.log.append("spawn_deduplicated", worker_id=worker.id, existing=child.id,
                           key="owner:" + (work or f"{worker.id}:{child.template}"))
        hint = ("用 wait 收取正式独验结论。" if reviewer else
                "用 wait 收回核验结果，主控亲自 run_checks。通过后自动派正式独验。")
        return f"原候选已由 {child.id} 核验。{hint}补充信息用 send。", child.id


def review_after_verification(runtime, worker, template):
    """Launch the configured reviewer at the first ready join, never on a failed check."""
    if not (template.required_review and template.coordination_only and verification_run(worker)
            and worker.checks_passed and worker.check_receipt and worker.check_receipt.current()):
        return ""
    review = template.required_review
    with runtime._lock:
        children = [w for w in runtime.workers.values() if w.parent_id == worker.id]
        if any(w.template == review for w in children):
            return ""
        if not children or any(w.status != "done" or w.id in runtime._followups for w in children):
            return ""
    reply, child_id = runtime._spawn_child(worker, template, {
        "template":review, "task":"在当前候选上独立复核原始需求和全部验收项。复跑冻结检查并亲自核验实际行为。"
                                "只读取证，保留候选版本和交付物，不返修。按实测报告缺口。",
    })
    if not child_id:
        return "\n正式独验尚未启动。" + reply
    return f"\n已派正式独验 {child_id}。主控继续核对原始要求和界面实拍，完成后用 wait 收取结论。"
