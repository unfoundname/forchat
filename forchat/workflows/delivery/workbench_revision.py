"""Validate and apply a same-owner revision to a frozen Workbench command plan."""
import re
from pathlib import Path
from subprocess import SubprocessError

from ...atomic_file import ordinary_project_file
from ...command_result import WORKBENCH_PACKAGE_BINDING
from ...primitives.workspace import worker_root
from ..command_scope import validate_planned_command_scope
from ..dispatch_acceptance import _valid_cases, prepare_cases
from ..dispatch_paths import bind_existing_command_cases, registered_slice
from .workbench_evidence import (
    clean_workbench_head,
    opted_workbench_head,
    validate_registered_package_plan,
)


def prepare_workbench_revision(runtime, sender, target, delivery, request):
    if (target.template != "workbench" or not runtime._is_control_sender(target, sender.id)
            or target.status not in ("done", "failed") or target.report is None
            or delivery is None or target.delivery != delivery):
        raise ValueError("命令计划只能由控制方按 after_delivery 续派原已结束的 Workbench")
    binding = target.dispatch_preflight or {}
    directory = binding.get("slice_checkout")
    if (binding.get("acceptance_owner") != "owner:build" or not directory
            or target.scope != [directory] or not runtime.worktree_factory):
        raise ValueError("命令计划修订需要 owner:build 的原登记工作树及范围")
    if (not isinstance(request, dict) or set(request) != {"source_commit", "acceptance_cases"}
            or not isinstance(cases := request.get("acceptance_cases"), list)
            or not isinstance(commit := request.get("source_commit"), str)
            or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit)):
        raise ValueError("command_plan 须包含完整 source_commit 和 acceptance_cases")
    root = worker_root(target, runtime.workspace)
    checkout = registered_slice(runtime.worktree_factory, root, directory)
    if checkout.resolve(strict=True) != checkout or clean_workbench_head(runtime.worktree_factory, checkout) != commit:
        raise ValueError("command_plan.source_commit 须匹配原负责人工作树的当前干净提交")
    arguments = bind_existing_command_cases(cases, directory)
    template = runtime.wf.workers[target.template]
    plan = prepare_cases({**arguments, "dedupe_key": "owner:build"}, template.dispatch_acceptance,
                         sender, None, root, runtime.guard, target.scope, template.owner_stages)
    validate_planned_command_scope(plan, template.command_scope)
    previous = {case["name"]: case for case in binding["acceptance_cases"]}
    replacement = {case["name"]: case for case in plan["acceptance_cases"]}
    if previous.keys() != replacement.keys() or any(
        _required_outcome(previous[name]) != _required_outcome(case)
        or not set(previous[name].get("after", [])) <= set(case.get("after", []))
        for name, case in replacement.items()
    ):
        raise ValueError("命令计划修订须保留原验收阶段、预期结果和前置依赖")
    old_outputs = {path for case in previous.values() for path in case.get("outputs", [])}
    new_outputs = {path for case in replacement.values() for path in case.get("outputs", [])}
    if missing := sorted((set(binding.get("outputs", {})) & old_outputs) - new_outputs):
        raise ValueError("新版命令计划遗漏原任务的必需产物：" + "、".join(missing))
    validate_registered_package_plan(runtime.dir, {**plan, "slice_checkout": directory})
    _require_ready_inputs(root, plan["acceptance_cases"])
    return {"acceptance_commit": commit, "acceptance_cases": plan["acceptance_cases"]}


def _required_outcome(case):
    return case.get("expected_exit", 0), case.get("expected_diagnostic")


def _require_ready_inputs(root, cases):
    generated = set()
    for case in cases:
        for name in case["inputs"]:
            if name in generated:
                continue
            try:
                ready = ordinary_project_file(root, Path(name)) is not None
            except (FileNotFoundError, NotADirectoryError):
                ready = False
            if not ready:
                raise ValueError(f"{case['name']} 的输入 {name} 既不在当前工作树，也不是前置阶段的产物")
        generated.update(case.get("outputs", []))


def _stage_contract(case):
    return (case["command"], case["inputs"], case.get("outputs", []), case.get("after", []),
            _required_outcome(case))


def current_workbench_signoff(runtime, target, update=None):
    """Only reuse a published PASS for the same executable plan and current bytes."""
    binding = target.dispatch_preflight or {}
    report = target.report
    cases = binding.get("acceptance_cases", [])
    if (target.template != "workbench" or target.status != "done" or not report or report.verdict != "PASS"
            or binding.get("acceptance_owner") != "owner:build" or not cases
            or target.id in getattr(runtime, "_followups", {})
            or not (runtime.dir / WORKBENCH_PACKAGE_BINDING).is_file()):
        return False
    if update and ({case["name"]: _stage_contract(case) for case in cases}
                   != {case["name"]: _stage_contract(case) for case in update["acceptance_cases"]}):
        return False
    try:
        validate_registered_package_plan(runtime.dir, binding)
        root = worker_root(target, runtime.workspace)
        commit = opted_workbench_head(runtime, target, root)
        if not commit or (update and commit != update["acceptance_commit"]):
            return False
        names = {case["name"] for case in cases}
        return (all(report.stage_receipts.get(name) == target.acceptance_receipts.get(name) for name in names)
                and _valid_cases(cases, target, root, source_commit=commit) == names)
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError, SubprocessError):
        return False


def apply_workbench_revision(worker, update):
    """Keep the same owner and authority while replacing the executable stage contract."""
    binding = worker.dispatch_preflight or {}
    old = {case["name"]: case for case in binding.get("acceptance_cases", [])}
    removed = old.keys() - {case["name"] for case in update["acceptance_cases"]}
    for name in removed:
        worker.acceptance_receipts.pop(name, None)
    changed: set[str] = set()
    for case in update["acceptance_cases"]:
        name = case["name"]
        if (name not in old or _stage_contract(case) != _stage_contract(old[name])
                or changed.intersection(case.get("after", []))):
            changed.add(name)
            worker.acceptance_receipts.pop(name, None)
    worker.dispatch_preflight = {**binding, **update}
    return sorted(changed)
