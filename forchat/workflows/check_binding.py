"""Workflow-specific binding and revision of check plans."""
from __future__ import annotations

from pathlib import Path
from subprocess import SubprocessError

from ..check_evidence import (
    candidate_fingerprints,
)
from ..check_specs import (
    DEFAULT_CHECK_TIMEOUT,
    check_scope_arguments,
    check_scope_problem,
)
from ..primitives.check_receipt import (
    effective_check_scope,
    same_check_scope,
    scope_baseline,
)
from .workflow_gates import can_bootstrap_check_scope, development_checks


def check_scope_matches_call(scope: dict, args: dict) -> bool:
    """Allow legacy explicit values only when they describe the frozen operation."""
    declared = check_scope_arguments(scope)
    requested = {**declared, **args}
    if requested["baseline_files"] is None:
        requested["baseline_files"] = []
    return (not check_scope_problem(requested)
            and requested["timeout_seconds"] == declared["timeout_seconds"]
            and same_check_scope(requested, declared))


def needs_slice_check_scope(template, worker):
    binding = getattr(worker, "dispatch_preflight", None) or {}
    root = (worker is not None and getattr(worker, "parent_id", None) is None
            and getattr(template, "dispatch_acceptance", "") == "requirement")
    return bool((root or binding.get("slice_checkout")) and can_bootstrap_check_scope(template)
                and effective_check_scope(worker, template) is None)


def review_candidate_problem(worker, root):
    preflight = worker.dispatch_preflight or {}
    if "review_candidate" not in preflight:
        return None
    pinned = preflight["review_candidate"]
    if not pinned or candidate_fingerprints(root, list(pinned)) != pinned:
        return "错误：本轮复核的候选文件已经改变或缺失，请交回差异，由派发方确认新候选后续派。"
    return None


def bind_updated_scope(runtime, worker, project, scope, cases, *, expected_baseline=None, **metadata):
    if problem := check_scope_problem(scope):
        raise ValueError(problem)
    baseline=scope_baseline(project,scope)
    if not baseline:
        raise ValueError("无法固定新的检查脚本与基准")
    if expected_baseline is not None and baseline != expected_baseline:
        raise ValueError("检查脚本与基准在绑定前发生变化")
    workflow = getattr(runtime, "wf", None)
    template = workflow.workers.get(worker.template) if workflow else None
    case_field = "integration_cases" if getattr(template, "dispatch_acceptance", "") == "commands" else "acceptance_cases"
    if getattr(template, "coordination_only", False):
        # A captured product image may be a frozen input itself. Keep the
        # coordinator's own observation separate, just like the reviewer's.
        frozen = {Path(p) for p in (*scope["candidate_files"], *scope.get("baseline_files", []))}
        if any(c.get("required_image") and Path(c["required_image"]) in frozen for c in cases):
            metadata.setdefault("binding_updates", {})["screenshot_owner"] = worker.id
    runtime.log.append("integration_checks_assigned",worker_id=worker.id,
                       delivery=getattr(worker,"delivery",1),scope=scope,baseline=baseline,cases=cases,
                       case_field=case_field,**metadata)
    worker.dispatch_preflight={**(worker.dispatch_preflight or {}),**metadata.get("binding_updates",{}),
                               "check_scope_baseline":baseline,case_field:cases}
    worker.check_scope=scope
    worker.checks_passed=worker.check_receipt=None


def refresh_scope_problem(runtime, worker, template, name, args):
    if worker.report is not None or name not in template.tools:
        return None
    if (name == "run_checks" and template.require_acceptance_plan and not worker.check_scope
            and (not isinstance(args, dict) or "check_scope" not in args)):
        return "错误：先用 spawn_batch 固定主需求验收项，合并后首次 run_checks 只需绑定 check_scope。"
    if (name == "run_checks" and isinstance(args, dict) and "check_revision" in args
            and template.dispatch_acceptance == "requirement"):
        from .slice_check_scope import rebind_requirement_checks
        if worker.parent_id or set(args) - {"check_revision", "timeout_seconds"}:
            return "错误：子需求的检查修订须由直属父级续派批准。主需求复验只传 check_revision。"
        timeout = (effective_check_scope(worker, template) or {}).get("timeout_seconds", DEFAULT_CHECK_TIMEOUT)
        if args.get("timeout_seconds", timeout) != timeout or type(args.get("timeout_seconds", timeout)) is bool:
            return "错误：不能在修订检查版本时修改已冻结的超时。只传 check_revision 即可。"
        try:
            with runtime._lock:
                rebind_requirement_checks(runtime, worker, args["check_revision"])
        except (OSError, RuntimeError, ValueError, SubprocessError) as exc:
            return f"错误：无法更新检查基准：{exc}"
        args.clear()
        return None
    if name == "run_checks" and isinstance(args, dict) and (
            "check_scope" in args or development_checks(getattr(runtime, "wf", None), template)):
        from .slice_check_scope import bind_slice_check_plan
        frozen = effective_check_scope(worker, template)
        nested = args.get("check_scope")
        if (frozen and not development_checks(runtime.wf, template)
                and isinstance(nested, dict) and set(args) <= {"check_scope", "timeout_seconds"}
                and ("timeout_seconds" not in nested or "timeout_seconds" not in args
                     or nested["timeout_seconds"] == args["timeout_seconds"])
                and check_scope_matches_call(frozen, {**nested, **{
                    k:v for k,v in args.items() if k == "timeout_seconds"}})):
            args.clear()
            return None
        supplied = args if "check_scope" in args else {"check_scope": args}
        result = bind_slice_check_plan(runtime, worker, template, supplied)
        if result is None:
            args.clear()
        return result
    if not runtime.refresh_check_scope:
        return None
    if name not in ("run_checks","spawn","spawn_batch") and not (
            name=="report" and isinstance(args,dict) and args.get("verdict")=="PASS"):
        return None
    try:
        runtime.refresh_check_scope(runtime,worker,signoff=name=="report")
    except (OSError,RuntimeError,ValueError) as exc:
        return f"错误：验收范围无法核定：{exc}"
    return None


def changed_baseline_notice(template, worker):
    if (getattr(worker, "dispatch_preflight", None) or {}).get("verify_existing"):
        return ("错误：临时检查已改变。由原负责人按原路径和参数自测失败项并交回新回执，"
                "保留原提交与其他检查，主控再用 run_checks({}) 重跑。")
    if template.dispatch_acceptance == "requirement" and worker.parent_id is None:
        return "错误：原检查基准发生变化。核对合入的检查修正后，用 run_checks 的 check_revision 指定当前完整提交。"
    return ("错误：当前检查基准与工作流验收声明不匹配。重复执行同一脚本不能恢复冻结回执；"
            "请向直属父 Worker 报告变动和 Git 提交。由其在续派时用 send_worker 的 check_revision 重绑原范围。")
