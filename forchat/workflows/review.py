"""Review scheduling, independent sign-off and delegated evidence checks."""
from __future__ import annotations

from ..primitives.check_receipt import (
    check_receipt_view,
    effective_check_scope,
    worker_handoff_receipt_current,
)
from ..primitives.unscoped_checks import workspace_check_problem
from ..primitives.worker_events import project_worker_events
from ..primitives.workspace import worker_workspace
from .delivery.delivery_commands import pending_delivery_problem
from .integration import stale_integration_notice
from .slice_delivery import unchanged_parallel_slice
from .slice_reconciliation import superseded_deliveries


def _unfinished(runtime, child, row) -> bool:
    future = runtime._futures.get(child.id)
    return (row is None or (future is not None and not future.done())
            or row["status"] in ("pending", "queued", "running") or row["awaiting_followup"])


def delegated_pass_problem(runtime, worker, view, signed_order=None, *, exclude_template=None) -> str:
    """Each assigned scope keeps its own current result, including across follow-ups."""
    if view.board.open_for(worker.id):
        return "共享任务板仍有未认领的需求，请先 wait 收回上游成果并派出就绪项。"
    superseded = superseded_deliveries(runtime, worker)
    for child in list(runtime.workers.values()):
        if child.parent_id != worker.id or child.id in superseded or child.template == exclude_template:
            continue
        if problem := delegated_child_problem(runtime, child, view, signed_order):
            return problem
    return ""


def delegated_child_problem(runtime, child, view, signed_order=None) -> str:
    row = view.workers.get(child.id)
    if _unfinished(runtime, child, row):
        return f"{child.id} 的本轮交付尚未结束，请先 wait_workers。"
    if row["status"] != "done" or (row["report"] or {}).get("verdict") != "PASS":
        return f"{child.id} 的委派范围尚未通过，请核对本轮报告。"
    if signed_order is not None and signed_order <= max(row["report_order"], row["done_order"]):
        return f"{child.parent_id} 仍需汇总 {child.id} 的最新报告。"
    tpl = runtime.wf.workers[child.template]
    if tpl.require_checks and not effective_check_scope(child, tpl) and (
            child.checks_passed is not True or workspace_check_problem(runtime, child, worker_workspace(runtime, child))):
        return f"{child.id} 本轮通过的检查与当前工作区不一致，请对该范围复验。"
    return _published_proof_problem(runtime, child, row, view)


def required_review_problem(runtime, worker, template: str, *, view=None, scoped_history=False) -> str:
    """Require a current review of the finished execution and, when scoped, its files."""
    if problem := pending_delivery_problem(runtime, worker):
        return problem
    if view is None:
        view = project_worker_events(runtime.log.iter_events())
    parent = view.workers.get(worker.id)
    if parent is None:
        return "缺少本轮交付的运行记录。"
    phase_start = -1 if scoped_history and worker.parent_id is not None else view.phase_start
    boundary = max(phase_start, parent["start_order"], parent["created_order"], parent["review_edit_order"])
    review_owner: dict[str, str | None] = {worker.id: None}
    delegated_end: dict[str, int] = {}
    reviews: list[dict] = []
    executions: list[tuple] = []
    for child in sorted(runtime.workers.values(), key=lambda item: item.depth):
        if child.parent_id not in review_owner:
            continue
        reviewer = child.parent_id == worker.id and child.template == template
        owner = child.id if reviewer else review_owner[child.parent_id]
        review_owner[child.id] = owner
        row = view.workers.get(child.id)
        if _unfinished(runtime, child, row):
            return f"{child.id} 的本轮交付尚未结束，请先 wait_workers。"
        end = max(row["report_order"], row["done_order"], row["created_order"])
        if reviewer:
            reviews.append(row)
        elif owner:
            delegated_end[owner] = max(delegated_end.get(owner, -1), end)
        else:
            executions.append((child, row, end))
    if not reviews:
        return f"请派发直接子 worker {template} 复核本轮候选。"
    latest = max(reviews, key=lambda row: max(row["start_order"], row["created_order"]))
    for review in reviews:
        if review is not latest and runtime.wf.workers[template].require_delegated_pass:
            # A fresh signer must see the full handoff, including late results from
            # its predecessor's team. The predecessor can be superseded afterwards.
            boundary = max(boundary, delegated_end.get(review["id"], -1))
        if review["status"] != "done" or (review["report"] or {}).get("verdict") != "PASS":
            boundary = max(boundary, review["report_order"], review["done_order"])
    if latest["status"] != "done" or (latest["report"] or {}).get("verdict") != "PASS":
        return f"{latest['id']} 最新一轮复核未通过，请修复后再次复核。"
    if latest["start_order"] <= boundary or any(
        end >= latest["start_order"] and not unchanged_parallel_slice(
            runtime, worker, runtime.workers[latest["id"]], latest, child, row, end,
        ) for child, row, end in executions
    ):
        return f"{template} 的通过结论早于本轮或最新交付；请针对当前候选重新复核。"
    if latest["report_order"] <= delegated_end.get(latest["id"], -1):
        return f"{template} 仍需汇总其子任务的最新复核结果。"
    reviewer = runtime.workers[latest["id"]]
    return stale_integration_notice(runtime, reviewer) or _published_proof_problem(runtime, reviewer, latest, view)


def _published_proof_problem(runtime, reviewer, row, view) -> str:
    reviewer_template = runtime.wf.workers[reviewer.template]
    if reviewer_template.require_check_receipt and not worker_handoff_receipt_current(
        reviewer, worker_workspace(runtime, reviewer),
    ):
        return f"{reviewer.id} 引用的验收回执已失效，请按当前候选和基准取得回执后重新派发复核。"
    reported_receipt = row["report"].get("check_receipt")
    if reported_receipt or effective_check_scope(reviewer, reviewer_template):
        current_receipt = check_receipt_view(reviewer)
        if current_receipt is None or (reported_receipt and current_receipt != reported_receipt):
            return f"{reviewer.id} 的验收回执已失效，请按当前候选和基准重新复核。"
    if reviewer_template.required_review and (problem := required_review_problem(
        runtime, reviewer, reviewer_template.required_review, view=view, scoped_history=bool(reported_receipt),
    )):
        return f"{reviewer.id} 的下游复核已失效：{problem}"
    if reviewer_template.require_delegated_pass:
        return delegated_pass_problem(runtime, reviewer, view, signed_order=row["report_order"])
    return ""



def bind_review(parent, parent_template, template, worker_id, binding):
    if not parent or not binding or template.dispatch_acceptance != "review":
        return binding
    if parent_template.coordination_only:
        binding = {**binding, "screenshot_owner":worker_id}
    if binding.get("review_parent") and parent_template.dispatch_acceptance == "requirement":
        owner = (parent.dispatch_preflight or {}).get("work_id", "root")
        binding = {**binding, "review_work_id": f"{owner}/@review-{template.name}"}
    return binding
