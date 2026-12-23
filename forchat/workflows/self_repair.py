"""Keep an incomplete owner's delivery open until its blocker has a traceable source."""
from __future__ import annotations

import re

from ..primitives.agent_scope import services_for
from ..primitives.retry_policy import needs_repair, repair_batches
from ..primitives.types import Report
from ..secrets_runtime import redact_secrets
from .candidate_verification import verification_run
from .delivery.delivery_records import INTEGRATION_GAP, integration_tip
from .integration import case_owners, check_repair_notice, owner_contacts, stale_integration_notice

_BOOKKEEPING = {"report", "compress", "write_plan", "write_note", "write_fact", "write_artifact", "update_worker_status", "rename",
                "read_plan", "read_worker_plan", "read_plan_history", "read_state", "inspect_worker"}
_LIMITATION = re.compile(
    r"禁止|不得|不准|不要|不允许|不能|不可|无法|不具备|未授权|未开放|未提供|未配置|"
    r"缺少|尚无|没有|离线|已停用|拒绝|无权限|受限|"
    r"\b(offline|unavailable|forbidden|denied|missing|absent|disabled|prohibited|"
    r"cannot|not|unreachable|unauthorized|restricted|blocked)\b", re.I,
)
_EXTERNAL_FAILURE = re.compile(
    r"\b(ENOSPC|EDQUOT|EACCES|EPERM|EAI_AGAIN|ENETUNREACH|permission denied|access denied|"
    r"no space left|disk full|network is unreachable|(?:machine|device|environment) (?:is )?(?:unavailable|offline))\b"
    r"|磁盘空间不足|拒绝访问|权限不足|(?:设备|机器|环境)(?:不在线|不可用|离线)", re.I,
)


def note_repair_action(worker, name, result, outcome):
    if not worker.pending_repair or name in _BOOKKEEPING:
        return
    if name == "bash":
        succeeded = bool(outcome and outcome["passed"])
    elif name == "run_checks":
        succeeded = worker.checks_passed is True
        if not succeeded:
            worker.pending_repair["needs_passing_check"] = True
    else:
        succeeded = not result.startswith(("错误：", "工具未执行"))
    if succeeded:
        worker.pending_repair["observed_action"] = name
    else:
        worker.pending_repair.pop("observed_action", None)


def _evidence_source(runtime, worker, quote):
    if sum(c.isalnum() for c in quote) < 4 or quote.upper() in {"PASS", "FAIL"}:
        return None
    # A quoted objective alone says nothing about why it cannot be completed.
    if _LIMITATION.search(quote):
        if quote in (worker.last_instruction or ""):
            return "current_instruction"
        if quote in worker.task and not worker.last_instruction:
            return "task"
    # A tool result may repeat a policy denial. Keep the host denial as its source.
    for event in runtime.log.query(type="tool_denied", worker_id=worker.id):
        if event.get("delivery") == worker.delivery and quote in str(event.get("reason") or ""):
            return f"tool_denied:{event['tool']}@{event['ts']}"
    coordinator = runtime.wf.workers[worker.template].coordination_only
    if coordinator:
        for event in runtime.log.query(type="command_environment_blocked", worker_id=worker.id):
            if event.get("delivery") == worker.delivery and any(
                    quote in str(event.get(field) or "") for field in ("detail", "reason")):
                return f"command_environment_blocked@{event['ts']}"
    for event in runtime.log.iter_events("tools"):
        if (event.get("type") == "tool_result" and event.get("worker_id") == worker.id
                and event.get("delivery") == worker.delivery and event.get("tool") not in _BOOKKEEPING
                and quote in str(event.get("result") or "")):
            if coordinator:
                # Wait/inspect contain claims from other workers, including the defect itself.
                if event["tool"] not in {"bash", "run_checks", "browser"}:
                    continue
                action = event.get("action_result")
                if (event["tool"] == "run_checks" and action == "denied"
                        and quote.startswith("整合提交链与派发基准不一致") and quote in INTEGRATION_GAP
                        and event["result"].startswith("错误：" + INTEGRATION_GAP)
                        and (worker.dispatch_preflight or {}).get("integration_base")
                        and integration_tip(runtime, worker) is None):
                    return f"integration_history@{event['ts']}"
                if action not in {"unavailable", "check_unavailable"} and not (
                    action in {"command_failed", "check_failed", "failed"} and _EXTERNAL_FAILURE.search(quote)
                ):
                    continue
            return f"{event['tool']}@{event['ts']}"
    return None


def _live_dependencies(runtime, worker):
    return [other.id for other in runtime.workers.values()
            if other is not worker and (worker.parent_id is None or other.parent_id == worker.id)
            and (other.status in ("pending", "queued", "running") or other.id in runtime._followups)]


def recover_wait(runtime, worker, tpl):
    """A silent coordinator still has actionable work when a dispatched repair is in flight."""
    with runtime._lock:
        active = _live_dependencies(runtime, worker)
    if active:
        return runtime._tool_wait_workers(worker, tpl, {"worker_ids": active, "until": "any", "include_receipts": True})
    return None


def coordinator_repair_notice(runtime, worker, template, candidate=None):
    if not template.coordination_only or not template.self_repair or verification_run(worker):
        return ""
    if detail := stale_integration_notice(runtime, worker) or check_repair_notice(runtime, worker):
        return detail
    reviewer = next((w for w in reversed(list(runtime.workers.values()))
                     if w.parent_id == worker.id and w.template == template.required_review), None)
    if reviewer and reviewer.report and reviewer.report.verdict != "PASS":
        return review_repair_notice(runtime, worker, reviewer, candidate)
    return ""


def repair_disposition(runtime, worker, candidate, blocker):
    """Under the scheduler lock: return an interim acknowledgement, or accept the blocker."""
    template = runtime.wf.workers[worker.template]
    notice = ""
    if template.coordination_only:
        if candidate.verdict != "PASS" and not verification_run(worker):
            notice = coordinator_repair_notice(runtime, worker, template, candidate)
        if not needs_repair(failed=candidate.verdict != "PASS", verification_only=verification_run(worker),
                            pending=bool(worker.pending_repair), actionable=bool(notice)):
            return None
    live = _live_dependencies(runtime, worker)
    fields = dict(worker_id=worker.id, delivery=worker.delivery, verdict=candidate.verdict,
                  summary=redact_secrets(candidate.summary))
    if candidate.verdict == "PASS":
        reason = None
        if live:
            reason = "还有在途任务，请先汇合。"
        elif worker.pending_repair.get("needs_passing_check") and worker.checks_passed is not True:
            reason = "上次未完成的检查仍缺当前候选的通过记录，请复验。"
        elif worker.pending_repair and not worker.pending_repair.get("observed_action"):
            reason = "上次未完成报告后尚无新的修复、排查或复验动作。"
        if reason:
            runtime.log.append("report_rejected", worker_id=worker.id, delivery=worker.delivery,
                               reason="repair_incomplete", error=reason)
            return "错误：" + reason
        return None
    reason = notice or "请在当前任务修复并复验，分工问题按原编号交给原负责人，检查已派修结果。"
    if live:
        reason = "仍有在途任务：" + "、".join(live) + "。继续推进独立工作并用 wait_workers 汇合。"
    elif (blocker is None and worker.parent_id and worker.missing_scope_delivery == worker.delivery
          and worker.checks_passed is False):
        reason = ("本轮已有脚本通过但无法核验整工作区的回执。完成其余可执行项后，直接提交 FAIL，"
                  "列全 unresolved；blocker.reason 说明范围缺失，evidence_quote 引用本轮 run_checks 的原文"
                  "「脚本通过，但宿主无法核验整个工作区」，resume_when 列明需要派发方绑定的检查脚本和候选文件。"
                  "重复同一检查、增测无关场景或调整报告排版均不能补齐此范围。")
    elif blocker is not None:
        keys = {"reason", "evidence_quote", "resume_when"}
        if (isinstance(blocker, dict) and set(blocker) == keys and candidate.unresolved
                and all(isinstance(v, str) and v.strip() for v in blocker.values())):
            quote = blocker["evidence_quote"].strip()
            source = _evidence_source(runtime, worker, quote)
            # A composed quote may include the host's exact diagnosis plus a
            # second receipt. Only attest the host-owned part in that case.
            scope_fact = "脚本通过，但宿主无法核验整个工作区"
            if (not source and candidate.verdict == "FAIL" and worker.parent_id
                    and worker.missing_scope_delivery == worker.delivery and worker.checks_passed is False
                    and scope_fact in quote and "check_scope" in blocker["reason"] + blocker["resume_when"]):
                quote = scope_fact
                source = _evidence_source(runtime, worker, quote)
            if source:
                cause, condition = blocker["reason"].strip(), blocker["resume_when"].strip()
                candidate.unresolved += [redact_secrets(f"阻塞：{cause}；继续条件：{condition}")]
                candidate.evidence += [redact_secrets(f"{source}：{quote}")]
                runtime.log.append("report_repair_blocked", **fields, reason=redact_secrets(cause),
                                   resume_when=redact_secrets(condition), source=source)
                return None
        reason = ("阻塞依据未能核对。需有外部限制原文、权限拒绝或本轮实际环境故障。"
                  "独验发现的缺陷和其他 Worker 的转述无法证明受阻。\n" + reason
                  if template.coordination_only else
                  "阻塞依据未能核对。填写 unresolved，blocker 中说明原因、解除条件，并引用当前任务、"
                  "控制方指令或本轮工具回执原文；能继续时先执行下一步。")
    needs_check = worker.checks_passed is False or bool(worker.pending_repair.get("needs_passing_check"))
    worker.pending_repair = {**candidate.to_dict(), "needs_passing_check": needs_check}
    worker.report_draft = {}
    runtime.log.append("report_repair_requested", **fields, reason=reason)
    return "已记录未完成项，本轮仍在进行。" + reason


def review_repair_notice(runtime, parent, reviewer, candidate=None):
    owners = case_owners(runtime, parent)
    issues = []
    findings: dict[str, dict] = {}
    for report in (reviewer.report, candidate):
        if report:
            for name, item in report.case_results.items():
                if item.get("status") != "passed":
                    findings.setdefault(name, item)
    for name, item in findings.items():
        targets = owner_contacts(owners.get(name, {}))
        issues.append(f"「{name}」{targets} {item.get('observation', '')[:180]}")
    if reviewer.report.unresolved:
        issues.extend(str(line)[:240] for line in reviewer.report.unresolved)
    detail = redact_secrets("\n".join(issues) or reviewer.report.summary)
    return (f"独验 {reviewer.id} 尚未通过。开发仍在继续。按缺陷用 send 并行续派给原负责人。"
            "同一负责人合并发一次，同一缺陷只选一个实现者。"
            f"用 wait 合入后按冻结范围复测，再 send 给 {reviewer.id} after_delivery={reviewer.delivery} 复核新候选。"
            "确有外部阻塞才用 unresolved 和 blocker 交回依据与恢复条件。\n" + detail[:3000])


def _return_findings(runtime, parent, reviewer, report):
    """Use the normal follow-up reservation. Only the original parent can start it."""
    services = services_for(runtime, parent)
    if (services.tool_pipeline or services.tools is not None and "send" not in services.tools
            or "send_worker" not in runtime.wf.workers[parent.template].tools
            or getattr(runtime, "_root_id", None) != parent.id):
        return []
    records = []
    for (wid, delivery), items in repair_batches(report.case_results, case_owners(runtime, parent)).items():
        owner = runtime.workers[wid]
        if (owner.status != "done" or owner.delivery != delivery or wid in runtime._followups
                or owner.parent_id != parent.id or owner.report is None):
            continue
        detail = "\n".join(f"「{name}」{observation}" for name, observation in items.items())
        message = (f"独验 {reviewer.id} 第 {reviewer.delivery} 轮未通过。修复以下本需求的缺陷并复跑对应检查，"
                   "交回变更与回执。其他已通过项不重复执行。\n" + redact_secrets(detail)[:3200])
        try:
            sent = runtime.post_message(wid, message, sender=parent.id, after_delivery=delivery,
                                        acceptance_cases=list(items))
        except (OSError, RuntimeError, ValueError) as exc:
            records.append(f"{wid} 未能续派，请主控核对。{redact_secrets(str(exc))[:260]}")
            continue
        if sent:
            records.append(f"{wid} 已续派 {list(items)}，用 wait 收取结果，不要重复派工。")
    return records


def notify_parent_repair(runtime, worker, candidate, blocker):
    parent = runtime.workers.get(worker.parent_id)
    if not parent or parent.status != "running" or candidate.verdict == "PASS":
        return
    template = runtime.wf.workers[parent.template]
    if not template.self_repair or verification_run(parent):
        return
    if template.coordination_only:
        if worker.template == template.required_review:
            notice = review_repair_notice(runtime, parent, worker)
            repairs = _return_findings(runtime, parent, worker, candidate)
            runtime._queue_input(parent, "\n".join([*repairs, notice]), sender=worker.id)
        elif candidate.unresolved or candidate.case_results or blocker:
            runtime._queue_input(parent, owner_repair_notice(worker, candidate, blocker), sender=worker.id)
        return
    runtime._queue_input(parent, owner_repair_notice(worker, candidate, blocker), sender=worker.id)


def owner_repair_notice(worker, candidate, blocker):
    condition = blocker.get("resume_when") if isinstance(blocker, dict) else None
    detail = redact_secrets((candidate.unresolved or [candidate.summary])[0])[:280]
    prerequisite = f"先补齐前置：{redact_secrets(str(condition))[:600]}。就绪后，" if condition else ""
    return (f"{worker.id} 第 {worker.delivery} 轮交回 {candidate.verdict}。待处理：{detail}。"
            f"{prerequisite}缺项归本实例时直接 send_worker 给 {worker.id}，"
            f"after_delivery={worker.delivery}，说明要补的差分和要复跑的检查。"
            "涉及其他已分派范围时，直接交该范围的原负责人。")


def last_repair_report(worker):
    if worker.pending_repair:
        return Report.from_dict(worker.pending_repair, worker.id)
    return None
