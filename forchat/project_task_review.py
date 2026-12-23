"""Verify that the finished project run has current independent review evidence."""
from __future__ import annotations

from pathlib import Path

from .heavy_installed_release import require_installed_release
from .primitives import EventLog
from .primitives.check_receipt import receipt_fields
from .primitives.run_delivery import RunDeliveryProjection
from .primitives.worker_events import project_worker_events
from .project_review_checkout import (
    project_review_receipt,
    project_reviewer,
    require_same_checkout_commit,
    review_checkout,
)
from .project_task_workflow import HEAVY_WORKFLOW
from .run_batch import RunBatch
from .run_definition import load_definition
from .run_history import root_delivery_outcome
from .worktree import GitWorktreeFactory


def reviewed_candidate(run: Path) -> tuple[str, dict, float, dict | None]:
    evidence = RunDeliveryProjection()
    archived = {}

    def events():
        for order, event in enumerate(EventLog.iter_existing(run, require_complete=True)):
            evidence.apply(event)
            if event.get("type") == "project_review_checkout_archived":
                archived[(event.get("worker_id"), event.get("delivery"))] = (order, event)
            yield event

    view = project_worker_events(events())
    if not view.finished:
        raise ValueError("运行没有完成，保留上次验收版本")
    if view.finished.get("status") == "cancelled":
        raise ValueError("任务已取消，保留上次验收版本")
    if view.finished.get("candidate_error"):
        raise ValueError(f"工作目录候选未能归档：{view.finished['candidate_error']}，保留上次验收版本")
    terminal = RunBatch.terminal_result(run, view.finished["status"], None, view)
    definition = load_definition(run / "workflow.json", run_snapshot=True)
    parent, delivery, latest = project_reviewer(view, definition)
    report = (latest["report"] or {}) if latest else {}
    if terminal["status"] != "done":
        outcome = root_delivery_outcome(view)
        if outcome.get("outcome") == "wall_clock":
            raise ValueError(outcome["outcomeDetail"])
        reason = str(report.get("summary") or "").strip()[:300] if report.get("verdict") != "PASS" else ""
        summary = f"本轮未验收通过（{terminal['verdict'] or terminal['status']}），保留上次验收版本"
        raise ValueError(f"{summary}。验收意见：{reason}" if reason else summary)
    if latest is None or latest["status"] != "done" or report.get("verdict") != "PASS":
        raise ValueError("缺少本轮的独立验收通过报告")
    signed = report.get("check_receipt")
    expected = (signed or {}).get("candidate_files", {})
    if definition.name == HEAVY_WORKFLOW and not expected:
        raise ValueError("Heavy 需要绑定本轮候选文件的独立检查回执，保留上次验收版本")
    state = evidence.current_check_state(latest["id"], latest["delivery"])
    if signed and (state is None or receipt_fields({**state, "delivery": latest["delivery"]}) != signed):
        raise ValueError("找不到与本轮验收报告一致的检查基准")
    if delivery is not None:
        if (delivery["status"] != "done" or (delivery["report"] or {}).get("verdict") != "PASS"
                or not latest["report_order"] < delivery["report_order"] < parent["report_order"]):
            raise ValueError("交付统筹未签收当前独立终验结果")
        if checkout := review_checkout(delivery, latest):
            workspace = (run / "workspace").resolve(strict=True)
            if workspace != (run.resolve() / "workspace"):
                raise ValueError("归档候选目录不能通过链接")
            order, record = archived.get((latest["id"], latest["delivery"]), (-1, {}))
            if not (latest["report_order"] < order < view.completion.order - 1
                    and record.get("checkout") == checkout.as_posix()
                    and record.get("baseline") == state["baseline"]
                    and isinstance(record.get("candidate_sha256"), str)
                    and record.get("candidate_sha256") == view.finished.get("candidate_sha256")):
                if not (workspace / ".git").is_dir():
                    raise ValueError("缺少与归档版本匹配的独立终验工作树证明")
                require_same_checkout_commit(workspace, GitWorktreeFactory(workspace, workspace / checkout.parts[0]),
                                             checkout)
            state = project_review_receipt(workspace, state, checkout)
            expected = state["candidate_files"]
    require_installed_release(run, definition, parent)
    return latest["id"], expected, view.finished.get("ts") or 0, state if signed else None
