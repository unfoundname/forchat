"""Small report gates shared by runtime tools."""
from __future__ import annotations

import json
from pathlib import Path

from ..check_evidence import file_fingerprints
from ..primitives.check_receipt import (
    check_receipt_view,
    effective_check_scope,
    worker_handoff_receipt_current,
)
from ..primitives.types import Report, WorkerInstance
from ..primitives.unscoped_checks import workspace_check_problem
from ..primitives.worker_events import project_worker_events
from ..primitives.workspace import check_declared_paths, delivery_outputs, worker_workspace
from ..secrets_runtime import redact_secrets
from .check_binding import needs_slice_check_scope
from .definition import WorkerTemplate
from .delivery.delivery_commands import handoff_problem
from .dispatch_acceptance import signoff_problem
from .integration import local_handoff_scope
from .report_cases import case_report_problem
from .report_input import (
    receive_report,
    record_report_problem,
    report_candidate,
    report_input_problem,
    restore_report_input,
    save_report_draft,
)
from .review import delegated_pass_problem, required_review_problem
from .review_handoff import handoff_proof, source_commit_problem
from .runtime_host import WorkflowHost
from .self_repair import notify_parent_repair, repair_disposition
from .slice_delivery import report_artifact_paths
from .slice_reconciliation import record_revision
from .verification_output import publish_evidence
from .workflow_gates import deferred_acceptance, development_checks


def report_contracts_problem(runtime, worker, used: dict[str, int]) -> str:
    contracts = runtime.state.get("contracts") or {}
    for key, version in used.items():
        current = contracts.get(key)
        if current is None:
            record_report_problem(runtime, worker, "unknown_contract", key=key)
            return f"错误：contracts_used 里的契约 {key} 不存在"
        if version != int(current.get("version", 1)):
            runtime.log.append("contract_version_mismatch", worker_id=worker.id,
                               key=key, declared=version, current=current.get("version"))
            record_report_problem(runtime, worker, "contract_version")
            return (f"错误：契约 {key} 已升到 v{current.get('version')}，"
                    f"你声明的是 v{version}；先 read_contracts 并同步实现/测试")
    return ""


def report_outputs(worker) -> list[str] | None:
    preflight = worker.dispatch_preflight or {}
    return (delivery_outputs(worker) or None) if preflight.get("report_required_outputs") else None


def declared_report_outputs(worker):
    preflight = worker.dispatch_preflight or {}
    if preflight.get("slice_checkout") and preflight.get("report_required_outputs"):
        return preflight.get("outputs", [])
    return report_outputs(worker) or []


def report_outputs_problem(runtime, worker, args, *, source_commit=""):
    outputs = report_outputs(worker)
    preflight = worker.dispatch_preflight or {}
    declared_outputs = declared_report_outputs(worker)
    if outputs is None and not (declared_outputs and args.get("artifacts")):
        return args, "", False
    root = worker_workspace(runtime, worker)
    if root is None or str(root) != preflight["workspace"]:
        return args, "错误：当前工作区与派发的产物声明不一致", False
    paths, extras = report_artifact_paths(runtime, worker, root, declared_outputs, args.get("artifacts", []),
                                         source_commit=source_commit)
    declared = {Path(path) for path in declared_outputs}
    listed = [path for path in paths if Path(path) in declared]
    required = (outputs or []) if args["verdict"] == "PASS" else listed
    if blocked := check_declared_paths(root, list(dict.fromkeys([*required, *listed])), runtime.guard, worker.scope):
        path, reason = blocked
        return args, f"错误：产物 {path} 当前不可交付：{reason}", False
    if args["verdict"] == "PASS" and preflight.get("require_output_changes"):
        baseline = preflight.get("output_baseline")
        current = file_fingerprints(root, required)
        if (preflight.get("output_baseline_delivery") != worker.delivery or baseline is None
                or current is None or current.keys() != baseline.keys()):
            return args, "错误：无法核对本轮必需产物与开工基线；可报告 FAIL。", False
        unchanged = [path for path in required if current[path] == baseline[path]]
        if unchanged:
            return args, "错误：本轮必需产物没有新变化：" + "、".join(unchanged), False
    missing = [path for path in required if path not in paths]
    detail = []
    if extras:
        detail.append("引用了未声明的工作区产物 " + "、".join(extras))
    if missing and "artifacts" in args:
        detail.append("缺少声明产物 " + "、".join(missing))
    normalized = {**args, "artifacts": list(dict.fromkeys([*paths, *missing]))}
    if detail:
        suggested = json.dumps(normalized["artifacts"], ensure_ascii=False)
        problem = ("错误：" + "；".join(detail)
                   + "。重交时可原样使用下列 artifacts 数组。临时证据和说明放在 evidence 或 summary。\n"
                   + suggested)
        return normalized, problem, True
    return normalized, "", False


def report_round_mode(runtime, worker, messages, round_no, limit, grace, reported):
    draft = worker.report_draft
    at_limit = limit is not None and round_no >= limit
    if draft and (draft.get("report_only") or at_limit) and not draft.get("correction_used"):
        draft["correction_used"] = True
        instruction = ("只纠正产物路径时，report 只传 artifacts，宿主沿用原报告其他字段。"
                       if draft.get("reason") == "artifact_reference" else "按下列错误提交完整报告。")
        messages.append({"role": "user", "content": (
            f"（最后一次报告纠正，只调用 report 并保留现有产物。{instruction}\n{draft['problem']}）"
        )})
        runtime.log.append("report_correction_round", worker_id=worker.id, round=round_no)
        return "report_only", True
    if draft.get("report_only"):
        return "report_correction_failed", grace
    if at_limit:
        if reported or grace:
            return "max_rounds", grace
        messages.append({"role": "user", "content": (
            "（已到轮次上限。这是最后一次机会：立即调用 report，写下当前结论/未完成项，不要再做任何探索。）"
        )})
        runtime.log.append("report_forced_round", worker_id=worker.id, round=round_no)
        return "normal", True
    return "normal", grace


def preserved_report(runtime, worker) -> Report | None:
    draft = worker.report_draft
    if not draft:
        return None
    report = Report.from_dict(draft["report"], worker.id)
    report.verdict = "FAIL"
    report.delivery_commands = []
    reason = draft.get("reason", "contract_reference")
    if reason == "contract_reference":
        report.contracts_used = {}
    artifacts = list(dict.fromkeys([*report.artifacts, *worker.written_paths]))
    if outputs := declared_report_outputs(worker):
        root = worker_workspace(runtime, worker)
        if root is not None and str(root) == worker.dispatch_preflight["workspace"]:
            artifacts, _ = report_artifact_paths(runtime, worker, root, outputs, artifacts)
        else:
            artifacts = worker.artifacts
        artifacts = [path for path in artifacts if path in worker.artifacts or (
            not check_declared_paths(root, [path], runtime.guard, worker.scope)
        )]
    report.artifacts = artifacts
    report.unresolved = [*report.unresolved, draft["problem"]]
    runtime.log.append("worker_delivery_preserved", worker_id=worker.id, delivery=worker.delivery,
                       reason=reason, artifacts=report.artifacts, verdict=report.verdict)
    return report


def min_children_problem(runtime, worker, tpl) -> str:
    required = getattr(tpl, "min_children", 0) or 0
    if not required:
        return ""
    children = dispatch_count(runtime, worker, tpl)
    if children >= required:
        return ""
    runtime.log.append(
        "report_rejected", worker_id=worker.id, reason="min_children",
        children=children, required=required,
    )
    return (
        f"错误：这个 worker 要求至少派生 {required} 个子 worker 才能 report；"
        f"当前只有 {children} 个。先 spawn_batch，不要自己串行做完"
    )


def dispatch_count(runtime, worker, template) -> int:
    requirements = getattr(template, "dispatch_acceptance", "") == "requirement"
    return sum(
        1 for item in runtime.workers.values()
        if getattr(item, "parent_id", None) == worker.id
        and (not requirements or (item.dispatch_preflight or {}).get("work_id"))
    )


def fanout_nudge(runtime, worker, tpl, round_no: int, *, background=False) -> str:
    required = getattr(tpl, "min_children", 0) or 0
    if not required:
        return ""
    lead = getattr(tpl, "coordination_only", False)
    if dispatch_count(runtime, worker, tpl) >= required or (lead and worker.id in getattr(runtime, "_dispatched_parents", ())):
        return ""
    if (getattr(worker, "dispatch_preflight", None) or {}).get("verify_existing"):
        return ""
    writes = getattr(worker, "write_count", 0) if lead else 0
    contracts = getattr(runtime, "state", {}).get("contracts") or {}
    frozen = lead and any(c.get("owner") == worker.id and c.get("status") == "frozen"
                          for c in contracts.values())
    # Remind once at each preparation milestone. File extensions and command
    # text cannot establish whether a change implements a product feature.
    stage = "contract_ready" if frozen else "preparation" if writes else "unassigned"
    if background and lead:
        stage = "setup_in_flight"
    sent = getattr(worker, "_fanout_stages", ())
    if stage in sent or (stage == "unassigned" and (round_no < 3 or sent)):
        return ""
    worker._fanout_stages = {*sent, stage}
    runtime.log.append(
        "fanout_nudge", worker_id=worker.id, round=round_no, required=required, writes=writes, reason=stage,
    )
    if stage == "setup_in_flight":
        return ("后台命令仍在运行。先 dispatch 不依赖它结果的需求，子工作树从已提交版本开工。"
                "契约和样例可用 shared 交接。需要这次命令的产物时再 wait，不要把未完成的结果当作已就绪。")
    if frozen:
        return ("已有冻结契约。能据此独立实现和自测的需求现在用 dispatch 同批派出。"
                "共享样例只交接一次，功能验证由认领人完成。")
    if lead and writes:
        return ("你已在整合根准备了文件。共享契约与共用环境可以由你建立。"
                "各分支需要继承的文件先提交，可凭样例开工的需求直接 dispatch。"
                "把产品行为、页面和功能方案的实验交给相应负责人接管，不用等待整份设计文档。")
    if lead:
        return ("先核对就绪需求。能用契约与最小夹具开工的直接 dispatch。"
                "只影响一项的未知条件交给该项负责人，其他需求继续并行。")
    return (
        f"（你还没有派生任何子 worker。按硬规则，现在必须立即调用 spawn_batch，"
        f"至少派生 {required} 个 worker；不要继续只做测量/截图，也不要直接 report。）"
    )


def min_writes_problem(runtime, worker, tpl) -> str:
    required = getattr(tpl, "min_writes", 0) or 0
    written = getattr(worker, "write_count", 0) or 0
    if not required or written >= required:
        return ""
    runtime.log.append(
        "report_rejected", worker_id=worker.id, reason="min_writes",
        written=written, required=required,
    )
    return (
        f"错误：这个 worker 要求至少写入 {required} 个文件才能 report；"
        f"当前只有 {written} 个。请用模板授权的写入工具完成产物。"
    )


class ReportMixin(WorkflowHost):
    def _tool_report(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        return receive_report(self, worker, tpl, args, self._finalize_report)

    def _finalize_report(self, worker, tpl, args):
        from ..primitives.runtime_tool_pipeline import current_jobs

        args = restore_report_input(worker, args)
        if args.get("verdict")=="PASS" and (jobs:=current_jobs(worker)) and jobs.active:
            jobs.deliver()
            if jobs.active:
                return "错误：请先 wait 收取后台命令结果再签收。"+", ".join(jobs.active)
        blocker = None
        if tpl.self_repair and isinstance(args, dict) and args.get("verdict") == "FAIL":
            args = args.copy()
            blocker = args.pop("blocker", None)
        partial = deferred_acceptance(getattr(self, "wf", None))
        problem = (case_report_problem(worker, args, allow_incomplete=True,
                                       local_handoff=local_handoff_scope(self,worker,tpl,args)) if partial else
                   report_input_problem(args) or case_report_problem(worker, args) or handoff_problem(self, worker, args))
        if problem:
            record_report_problem(self, worker, "invalid_report", error=redact_secrets(problem))
            return problem
        scope = effective_check_scope(worker, tpl)
        source_commit = ""
        if "review_commit" in args and args["verdict"] != "PASS":
            return "错误：未通过的报告请省略 review_commit；登记过工作树时，用 source_commit 核对实际候选。"
        if args["verdict"] == "PASS":
            source_commit, problem = handoff_proof(self, worker, args)
            if problem:
                record_report_problem(self, worker, "slice_delivery", error=problem)
                return f"错误：{problem}"
            if tpl.require_check_receipt and not worker_handoff_receipt_current(
                worker, worker_workspace(self, worker),
            ):
                record_report_problem(self, worker, "check_handoff_invalidated")
                return "错误：开工验收回执已失效；请报告受阻并由上游重新验收、派发。"
            contracts = self.state.get("contracts") or {}
            contract_draft = worker.report_draft and worker.report_draft.get("reason", "contract_reference") == "contract_reference"
            if contracts and contract_draft and not args.get("contracts_used"):
                record_report_problem(self, worker, "contract_reference_removed")
                return "错误：纠正报告时请填写实际使用的契约；未能确认时可用 FAIL 说明。"
            if tpl.repair_stall_limit and (worker.checks_passed is False or worker.repair_progress.get("failed")):
                record_report_problem(self, worker, "repair_checks")
                return "错误：返修的最近一次检查仍失败。请复验，或报告 FAIL 和阻塞证据。"
            problem = min_children_problem(self, worker, tpl) or min_writes_problem(self, worker, tpl)
            if problem:
                return problem
            if needs_slice_check_scope(tpl, worker):
                record_report_problem(self, worker, "initial_check_scope")
                return "错误：本切片尚未冻结验收范围。请用 run_checks 绑定已提交的检查与候选，再取得通过回执。"
            if tpl.require_checks and not scope and worker.checks_passed is not True:
                problem = ("错误：当前交付没有有效的 run_checks 通过记录。查看最近的检查结果，修复失败项或重验当前候选。"
                           "若检查范围无法核验，由派发方绑定 check_scope。受阻可直接提交 FAIL。")
                record_report_problem(self, worker, "checks", error=problem)
                return problem
            if getattr(tpl, "require_hygiene", False) and worker.hygiene_passed is not True:
                record_report_problem(self, worker, "hygiene")
                return "错误：这个 worker 要求先跑 repo_hygiene 且 HYGIENE PASS 才能 report"
            if getattr(tpl, "require_contracts", False):
                problem = self._verify_contracts(worker, tpl)
                if problem:
                    record_report_problem(self, worker, "contract")
                    return problem
            if getattr(tpl, "require_coverage", False):
                problem = self._check_coverage(worker=worker)
                if problem:
                    record_report_problem(self, worker, "coverage")
                    return problem
            problem = report_contracts_problem(self, worker, args.get("contracts_used", {}))
            if problem:
                available = json.dumps({k: v.get("version", 1) for k, v in contracts.items()},
                                       ensure_ascii=False)
                save_report_draft(worker, args, problem, "contract_reference")
                correction = ("本次运行没有注册契约。请省略 contracts_used 或填 {} 后重交 report。"
                              if not contracts else
                              f"当前可引用的 ID 和版本：{available}。核对实际使用的契约后重交 report。")
                return f"{problem}。已保留提交内容。{correction}仅纠正引用时不需要重新写文件。"
        with self._lock:
            captures: list[dict] = []
            record = not development_checks(getattr(self, "wf", None), tpl)
            if args["verdict"] == "PASS" and (problem := signoff_problem(self, worker, tpl, captures=captures, record=record)):
                return problem
            if (worker.parent_id is None or tpl.dispatch_acceptance == "requirement") and self._mailbox_size(
                    worker.id, urgent_only=True):
                record_report_problem(self, worker, "pending_input")
                return "错误：还有已接收的新指令未处理；先处理输入再 report"
            if tpl.required_review and args["verdict"] == "PASS":
                problem = required_review_problem(self, worker, tpl.required_review)
                if problem:
                    record_report_problem(self, worker, "required_review",
                                    reviewer=tpl.required_review, error=redact_secrets(problem))
                    return "错误：" + problem
            if tpl.require_delegated_pass and args["verdict"] == "PASS":
                problem = delegated_pass_problem(self, worker, project_worker_events(self.log.iter_events()))
                if problem:
                    record_report_problem(self, worker, "delegated_pass", error=redact_secrets(problem))
                    return "错误：" + problem
            if (worker.parent_id is None and (tpl.require_checks or tpl.required_review) and args["verdict"] == "PASS"
                    and any(not future.done() for future in self._futures.values())):
                record_report_problem(self, worker, "unfinished_workers")
                return "错误：尚有未完成的派发/续派；先 wait_workers 汇合，再做最终验收"
            if args["verdict"] == "PASS" and tpl.require_checks and scope is None:
                problem = workspace_check_problem(self, worker, worker_workspace(self, worker))
                if problem:
                    worker.checks_passed = worker.workspace_check = None
                    self.log.append("checks_invalidated", worker_id=worker.id, delivery=worker.delivery, tool="report")
                    record_report_problem(self, worker, "checks", error=problem)
                    return problem
            include_receipt = args.get("include_check_receipt", False)
            needs_receipt = include_receipt or (scope is not None and args["verdict"] == "PASS")
            receipt = check_receipt_view(worker) if needs_receipt and scope is not None else None
            if needs_receipt and receipt is None:
                record_report_problem(self, worker, "checks")
                if scope is None:
                    return "错误：本实例没有 check_scope。省略 include_check_receipt，按实际检查结果 report。"
                worker.checks_passed = False
                worker.check_receipt = None
                return ("错误：缺少与本实例 check_scope 及当前文件匹配的通过回执。按 check_scope 重验后可附回执；"
                        "若只报告未验证的阻塞，可省略 include_check_receipt 并提交 FAIL。")
            args, problem, correctable = report_outputs_problem(self, worker, args, source_commit=source_commit)
            if problem:
                reason = "artifact_reference" if correctable else "artifact_unavailable"
                record_report_problem(self, worker, reason, error=redact_secrets(problem))
                if correctable:
                    save_report_draft(worker, args, problem, reason, blocker=blocker)
                return problem
            if args["verdict"] == "PASS":
                for kind in ("browser", "installed"):
                    if not (signoff := getattr(self, f"{kind}_signoff", None)):
                        continue
                    try:
                        signoff_receipt = signoff(worker)
                    except (OSError, RuntimeError, ValueError) as exc:
                        record_report_problem(self, worker, f"{kind}_receipt", error=str(exc))
                        return f"错误：{exc}"
                    if signoff_receipt:
                        args = {**args, "evidence": list(dict.fromkeys([*args.get("evidence", []), signoff_receipt]))}
            candidate = report_candidate(worker, args)
            candidate.source_commit = source_commit
            if source_commit or "source_commit" in args:
                record_revision(self, worker, candidate)
                claim = {"source_commit": source_commit} if source_commit else args
                if problem := source_commit_problem(self, worker, claim, candidate.slice_revision.get("head", "")):
                    record_report_problem(self, worker, "slice_delivery", error=problem)
                    return f"错误：{problem}"
            if tpl.self_repair:
                progress = repair_disposition(self, worker, candidate, blocker)
                if progress is not None:
                    return progress
            if candidate.verdict == "PASS" and tpl.dispatch_acceptance == "commands":
                candidate.stage_receipts = dict(worker.acceptance_receipts)
            if worker.parent_id is None and candidate.verdict == "PASS" and self.root_pass_guard:
                if problem := self.root_pass_guard(self, worker):
                    record_report_problem(self, worker, "root_signoff", error=redact_secrets(problem))
                    return f"错误：{problem} 如当前环境无法完成，可报告 FAIL 及待验依据。"
            if candidate.verdict == "PASS" and captures:
                publish_evidence(self, worker, captures)
            worker.report = candidate
            if not candidate.slice_revision:
                record_revision(self, worker, candidate)
            worker.pending_repair = {}
            if receipt is not None and args.get("include_check_receipt", True):
                worker.report.check_receipt = receipt
            worker.report_draft = {}
            notify_parent_repair(self, worker, candidate, blocker)
        self._run_hooks(worker, "on_report")
        return "report 已记录"
