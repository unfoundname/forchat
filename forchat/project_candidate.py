"""Freeze the ordinary files of a bound project before its terminal event is visible."""
from __future__ import annotations

from .input_snapshot import freeze_input_tree
from .primitives.check_receipt import published_check_receipt_view
from .primitives.worker_events import project_worker_events
from .primitives.workspace import delivery_outputs, worker_root
from .project_git_history import capture_project_git_end
from .project_input import input_filter
from .project_review_checkout import (
    project_review_receipt,
    project_review_scope,
    project_reviewer,
    require_same_checkout_commit,
    review_checkout,
)
from .project_task_workflow import combined_delivery_review
from .workflows.delivery.workbench_evidence import clean_workbench_head


def _nested_review(runtime):
    if not combined_delivery_review(runtime.wf) or runtime.wf.workers[runtime.wf.entry].required_review:
        return None
    root = runtime.workers[runtime._root_id]
    if root.status != "done" or root.report is None or root.report.verdict != "PASS":
        return None
    _, lead, reviewer = project_reviewer(project_worker_events(runtime.log.iter_events()), runtime.wf)
    if not lead or not reviewer:
        raise ValueError("项目归档缺少本轮交付统筹和独立终验")
    checkout = review_checkout(lead, reviewer)
    if checkout is None:
        return None
    worker = runtime.workers[reviewer["id"]]
    if published_check_receipt_view(worker) is None:
        raise ValueError("项目归档缺少当前候选的独立终验回执")
    return reviewer, checkout, worker.check_receipt.state()


def freeze_project_candidate(runtime) -> str:
    source = runtime.workspace.root
    destination = runtime.dir / "workspace"
    retained = set()
    for worker in runtime.workers.values():
        if worker_root(worker, runtime.workspace) != source:
            continue
        retained.update(delivery_outputs(worker))
        if worker.report:
            retained.update(path for path in worker.report.artifacts if not path.startswith("artifacts/"))
            if signed := worker.report.check_receipt:
                retained.update(signed.get("candidate_files", {}))
            if worker.parent_id is None and worker.report.verdict == "PASS":
                for case in (worker.dispatch_preflight or {}).get("acceptance_cases", []):
                    stage = worker.report.stage_receipts.get(case["name"], {})
                    if stage.get("ok"):
                        retained.update(stage["outputs"])
        if receipt := worker.check_receipt:
            retained.update(receipt.candidates)
            retained.update(receipt.references)
            retained.update(check["script"] for check in receipt.checks)
    nested = _nested_review(runtime)
    if nested:
        reviewer, checkout, receipt = nested
        commit = require_same_checkout_commit(source, runtime.worktree_factory, checkout)
        scope = project_review_scope(receipt, checkout)
        retained.update(scope["candidate_files"])
        retained.update(scope["baseline_files"])
        retained.update(check["script"] for check in scope["checks"])
    digest = freeze_input_tree(source, destination, ignore=input_filter(source, use_git=True, verified_outputs=retained))
    if nested:
        project_review_receipt(destination, receipt, checkout)
        if clean_workbench_head(runtime.worktree_factory, source) != commit:
            raise ValueError("归档期间项目整合提交已变化")
        runtime.log.append("project_review_checkout_archived", worker_id=reviewer["id"], delivery=reviewer["delivery"],
                           checkout=checkout.as_posix(), commit=commit, baseline=receipt["baseline"], candidate_sha256=digest)
    capture_project_git_end(runtime.dir, source)
    return digest
