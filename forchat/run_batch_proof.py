"""Verify the current publication an integration worker reported for a batch run."""
from __future__ import annotations

import hashlib
from pathlib import Path

from .primitives.check_receipt import handoff_receipt_current, matching_manifest, receipt_fields
from .primitives.worker_events import WorkerEventView


def publication_proof(run_dir: Path, view: WorkerEventView, declaration: dict) -> dict:
    template, manifest = declaration["template"], declaration["manifest"]
    selected = max(
        (worker for worker in view.workers.values()
         if worker["parent"] is not None and worker["template"] == template
         and max(worker["created_order"], worker["start_order"]) >= view.phase_start),
        key=lambda worker: max(worker["created_order"], worker["start_order"]), default=None,
    )
    report = (selected["report"] or {}) if selected else {}
    if (selected is None or selected["status"] != "done" or report.get("verdict") != "PASS"
            or manifest not in report.get("artifacts", [])):
        raise ValueError(f"未找到整合模板 {template} 对 {manifest} 的通过交付")

    created = selected["created"] or {}
    preflight = created.get("dispatch_preflight", {})
    handoff = preflight.get("check_receipt", {})
    state = preflight.get("check_receipt_state")
    workspace = (run_dir / "workspace").resolve()
    if not handoff_receipt_current(workspace, state, expected_baseline=preflight.get("check_scope_baseline")):
        raise ValueError("整合的验收回执已失效或不匹配当前文件")
    source_id = handoff.get("worker_id")
    source = view.workers.get(source_id, {})
    source_report = source.get("report") or {}
    source_receipt = receipt_fields(handoff)
    expected = {"baseline": state["baseline"], "files": state["candidate_files"]}
    if (source.get("status") != "done" or source.get("delivery") != handoff.get("delivery")
            or source_report.get("verdict") != "PASS" or source_report.get("check_receipt") != source_receipt
            or state["baseline"] != handoff.get("baseline") or state["candidate_files"] != handoff.get("candidate_files")):
        raise ValueError("验收 worker 的当前交付与整合实际收到的回执不一致")

    destination = (workspace / manifest).resolve()
    if not destination.is_relative_to(workspace) or not destination.is_file():
        raise ValueError(f"发布清单不存在或超出工作区：{manifest}")
    try:
        payload = destination.read_bytes()
        matches = matching_manifest(payload, state)
    except (OSError, ValueError) as exc:
        raise ValueError(f"发布清单无法按 JSON 核对：{manifest}") from exc
    if not matches:
        raise ValueError(f"发布清单与整合收到的基准和文件哈希不一致：{manifest}")
    return {
        "worker_id": created["worker_id"],
        "verification_worker_id": source_id,
        "verification_delivery": source["delivery"],
        "manifest": manifest,
        "manifest_sha256": hashlib.sha256(payload).hexdigest(),
        **expected,
    }
