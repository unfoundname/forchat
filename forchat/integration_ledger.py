"""Read-only Git and run-history audit for an integration candidate."""
import json

from .atomic_file import write_atomic_text
from .integration_workers import original_team
from .primitives import EventLog
from .primitives.types import Report
from .workflows.slice_reconciliation import RESOLVED_DECISIONS, capture, reconcile
from .worktree import GitWorktreeFactory


def inspect_team(project, ref, source, exclusions=()):
    lead, owners = original_team(source)
    events = list(EventLog.iter_existing(source))
    created = {e["worker_id"]: e for e in events if e["type"] == "worker_created"}
    factory = GitWorktreeFactory(project, project / ".worktrees" / source.name)
    target = factory.revision(project, ref)
    rows = []
    for owner in owners:
        reports = [e for e in events if e["type"]=="report" and e.get("worker_id")==owner]
        last = reports[-1] if reports else {}
        report = Report.from_dict(last.get("report", {}), owner)
        plan = dict(created[owner]["dispatch_preflight"])
        parent = created[lead]["dispatch_preflight"]
        plan.setdefault("origin_checkout", parent.get("slice_checkout", "."))
        checks = [e for e in events if e["type"]=="checks_result" and e.get("worker_id")==owner
                  and e.get("delivery", 1)==last.get("delivery", 1)]
        revision = capture(factory, project, plan, report, checks, created[owner].get("check_scope"))
        revision["reported_head"] = report.slice_revision.get("head") or report.source_commit or None
        revision["verdict"] = last.get("report", {}).get("verdict")
        revision["delivery"] = last.get("delivery")
        revision["observed_origin_branch"] = factory.branch(project / plan["origin_checkout"])
        row = reconcile(factory, target, owner, revision, exclusions)
        if row["decision"] == "return_to_owner":
            row["order"] = {"sender": lead, "worker_id": owner, "after_delivery": row["delivery"],
                            "message": f"请在 {row['checkout']} 核对 {row.get('branch')} 的 HEAD {row.get('head')}，"
                                       f"从 {row['origin_checkout']} 基准 {row['base']} 派生。"
                                       f"派单时来源分支：{row.get('origin_branch') or '历史未记录'}；"
                                       f"来源树当前分支：{row['observed_origin_branch']}。目标 {ref}@{target} "
                                       "未包含该提交；请向统筹交回差异、未过检查及建议合入或排除的理由。"}
        elif row["decision"] == "needs_merge":
            row["assignee"] = lead
        rows.append(row)
    return {"target_ref":ref, "target":target, "source_run":source.name, "lead":lead, "workers":rows,
            "ready": all(r["decision"] in RESOLVED_DECISIONS for r in rows)}


def write_ledger(output, ledger):
    output.mkdir(parents=True, exist_ok=True)
    write_atomic_text(output / "slice-reconciliation.json", json.dumps(ledger, ensure_ascii=False, indent=2))
