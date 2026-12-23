"""Explicit collection of accepted, directly delegated implementation commits."""
import json
import re
from pathlib import Path
from subprocess import SubprocessError

from ..check_specs import relative_check_path
from ..primitives.report_read import normalize_wait_targets
from ..primitives.task_board import change
from ..primitives.worker_events import project_worker_events
from ..primitives.workspace import worker_root
from ..worktree import GitWorktreeFactory, git_at, ignored_paths
from .delivery.delivery_commands import preserved_outputs, retained_builds
from .delivery.runtime_project_commands import command_waits_for_dispatch
from .merge_checks import offered_checks
from .review import delegated_child_problem
from .runtime_tool_effects import record_tool_effects, registered_checkout
from .slice_delivery import slice_commit
from .verification_output import private_evidence
from .visual_evidence import merged_preview_note
from .workflow_gates import deferred_acceptance


def _merge_tool(runtime, template):
    return next((name for name in ("bash", "git")
                 if name in template.tools and name in runtime.external), None)


def can_merge_slices(runtime, parent, template):
    return (supports_merge(runtime, parent, template)
            and not command_waits_for_dispatch(runtime, template, parent))


def supports_merge(runtime, parent, template):
    isolation = getattr(runtime, "isolation", None)
    if (not parent or not getattr(runtime, "shared_workspace", False)
            or not isinstance(getattr(runtime, "worktree_factory", None), GitWorktreeFactory)
            or getattr(isolation, "filesystem", "workspace") != "workspace"
            or getattr(isolation, "process", "child") == "none"
            or template.command_scope or template.dispatch_acceptance in ("commands", "review")
            or not _merge_tool(runtime, template)
            or not any(runtime.wf.workers[name].implementation_worktree for name in template.can_spawn)):
        return False
    directory = (parent.dispatch_preflight or {}).get("slice_checkout")
    if parent.parent_id is None:
        return not parent.scope and not directory and parent.id == runtime._root_id
    return template.implementation_worktree and relative_check_path(directory) and parent.scope == [directory]


def merge_request_problem(runtime, parent, template, args):
    if type(args.get("merge", False)) is not bool:
        return "wait_workers.merge 须为布尔值。"
    if not args.get("merge"):
        return ""
    if not can_merge_slices(runtime, parent, template):
        return "当前模板没有整合工作树或合并权限。"
    if set(args) - {"merge", "worker_ids", "include_receipts", "until", "timeout_seconds"}:
        return "合并只接受 wait_workers 的声明参数。"
    if "worker_ids" in args:
        ids = args["worker_ids"]
        if not isinstance(ids, list) or not ids or not all(isinstance(key, str) and key.strip() for key in ids):
            return "合并需要非空 worker_ids 数组，或省略以选择全部直接子项。"
        with runtime._lock:
            for wid in normalize_wait_targets(runtime.workers, ids, parent.id):
                if wid not in runtime.workers or runtime.workers[wid].parent_id != parent.id:
                    return f"只能合并直属子项，请核对 {wid}。"
    return ""


def _verified_submission(runtime, parent, child, view):
    row = view.workers.get(child.id)
    report = child.report
    if (child.parent_id != parent.id or child.template not in runtime.wf.workers[parent.template].can_spawn
            or not runtime.wf.workers[child.template].implementation_worktree or child.id in runtime._followups
            or child.status != "done" or not report or report.verdict != "PASS" or report.review_commit
            or report.worker_id != child.id or report.status != "done"
            or not re.fullmatch("[0-9a-f]{40}([0-9a-f]{24})?", report.source_commit or "")
            or not row or row["parent"] != parent.id or row["delivery"] != child.delivery
            or row["scope"] != child.scope or row["template"] != child.template
            or (row["report"] or {}).get("source_commit") != report.source_commit
            or row["report"].get("slice_revision") != report.slice_revision):
        raise ValueError("没有可合入的本轮直属实现 PASS 提交，请核对报告或续派原负责人。")
    if problem := delegated_child_problem(runtime, child, view):
        raise ValueError(problem)
    return report.source_commit


def _authorize(runtime, parent, origin, commit, paths):
    tool = _merge_tool(runtime, runtime.wf.workers[parent.template])
    operation = ["merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", commit]
    args = {"args": operation} if tool == "git" else {"command": ["git", *operation]}
    if runtime.guard and (problem := runtime.guard("git" if tool == "git" else "bash",
            json.dumps({**args, "cwd": origin, "paths": paths}), parent.scope)):
        raise ValueError(f"策略拒绝合并：{problem}")
    return operation


def _collect(runtime, parent, child, view):
    factory, root = runtime.worktree_factory, runtime.workspace.root
    binding = child.dispatch_preflight or {}
    directory = binding.get("slice_checkout")
    parent_binding = parent.dispatch_preflight or {}
    origin = parent_binding.get("slice_checkout") or "."
    base = binding.get("slice_base")
    with runtime._lock:
        if runtime._worker_interrupt_reason(parent):
            raise ValueError("任务已停止。")
        delivery = child.delivery
        source = _verified_submission(runtime, parent, child, view)
        revision = child.report.slice_revision
    if (root != factory.repo or root.resolve(strict=True) != root
            or any(worker_root(w, runtime.workspace) != root for w in (parent, child))
            or child.scope != [directory] or binding.get("origin_checkout") != origin
            or not re.fullmatch("[0-9a-f]{40}([0-9a-f]{24})?", base or "")):
        raise ValueError("来源工作树、基准或范围与派发记录不符。")
    target = root if origin == "." else registered_checkout(factory, root, origin)
    tree = registered_checkout(factory, root, directory)
    if not target or not tree or (target / ".git").resolve(strict=True) != target / ".git":
        raise ValueError("来源或整合工作树的 Git 登记发生变化。")
    _authorize(runtime, parent, origin, source, [])
    if (tree.parent != (factory.target_root if target == root else target / ".worktrees")
            or revision.get("checkout") != directory or revision.get("base") != base
            or revision.get("origin_checkout") != origin or revision.get("origin_branch") != binding.get("origin_branch")
            or revision.get("head") != source or revision.get("branch") != binding.get("slice_branch")
            or factory.branch(tree) != binding.get("slice_branch") or slice_commit(runtime, child) != source):
        raise ValueError("切片已偏离签收的工作树、分支或提交，请原负责人重新交付。")
    current, branch = factory.position(target)
    if (branch == "HEAD" or branch != binding.get("origin_branch")
            or (target != root and branch != parent_binding.get("slice_branch"))):
        raise ValueError("目标分支或派发基准发生变化。")
    if source == current or (current != base and factory.contains(source, current, target)):
        if not any(e.get("owner")==child.id and e.get("owner_delivery")==delivery and e.get("head")==source
                   and e.get("target")==current and e.get("decision")=="integrated" for e in
                   runtime.log.query(type="slice_reconciled", worker_id=parent.id)):
            change(runtime,"slice_reconciled", worker_id=parent.id, owner=child.id, owner_delivery=delivery,
                               base=base, branch=revision["branch"], head=source, target=current,
                               decision="integrated", reason="当前提交已包含该交付，无需重复合并")
        return f"已包含 {source}，无需重复合并。"
    if current != base and not factory.contains(base, current, target):
        if owner := binding.get("base_owner"):
            return (f"已收回执，暂缓合并。工作树基于 {owner} 的中间提交 {base}。"
                    f"请用 wait 同时收取 {owner} 和 {child.id}，先合入上游正式提交。")
        raise ValueError("目标工作树已偏离派发基准。")
    candidate, paths = factory.prepare_merge(target, current, source, base, retained=preserved_outputs(runtime, parent))
    if deferred_acceptance(runtime.wf):
        # A declared image may itself be a product deliverable. The root and
        # reviewer capture their own copies when that image is a frozen input.
        declared = {Path(case["required_image"]) for plan in (parent_binding, binding)
                    for case in plan.get("acceptance_cases", []) if case.get("required_image")}
        scratch = ignored_paths(target, [p for p in paths if private_evidence(p) and Path(p) not in declared])
        if scratch:
            raise ValueError("临时证据已被强制加入 Git，整合目录未修改。请原负责人保留工作树文件，"
                             "从本次未合入提交撤下这些路径，再按原目标自测：" + "、".join(sorted(scratch))[:420])
    operation = _authorize(runtime, parent, origin, candidate, paths)
    if factory.position(tree) != [source, binding["slice_branch"]] or factory.position(target) != [current, branch]:
        raise ValueError("工作树在合并前发生变化，请重新核对交付。")
    with runtime._lock:
        if (runtime._worker_interrupt_reason(parent) or child.delivery != delivery
                or _verified_submission(runtime, parent, child, project_worker_events(runtime.log.iter_events())) != source):
            raise ValueError("任务或工作树在合并前发生变化，请重新核对交付。")
        result = git_at(target, *operation, timeout=30)
        if result.returncode:
            raise ValueError("Git 未完成合并：" + (result.stderr or result.stdout)[-500:])
        record_tool_effects(runtime, parent, "git", "已合并", {"args": operation, "cwd": origin})
    if factory.revision(target) != candidate or (source != candidate and not factory.integrated(source, target)):
        raise ValueError("合并后的 HEAD 与候选不一致，请核对目标工作树。")
    retained = retained_builds(runtime, parent, paths, current, target, target=candidate)
    prechecks = offered_checks(runtime, child)
    change(runtime,"slice_merged", worker_id=parent.id, delivery=parent.delivery, owner=child.id,
                       owner_delivery=delivery, head=source, previous=current, target=candidate, checkout=origin,
                       **prechecks, **({"retained_builds":retained} if retained else {}))
    message = "请在整合后复验。"
    if retained:
        origins = {row["built_at"][:12] for row in retained if row.get("outputs") and not row.get("setup_marker")}
        if origins:
            message = (f"已核对构建输入及产物摘要，保留原构建提交 {'、'.join(sorted(origins))} 的产物。"
                       "严格核对提交号时按交付计划更新发布记录。仍需在当前版本验包、整合检查和独验。")
        if any(row.get("setup_marker") for row in retained):
            message += "已核对依赖安装记录，无需再次安装。"
    message += "".join(prechecks.get("merge_check_notices", ()))
    return f"已合并 {source} → {candidate}。" + message + merged_preview_note(runtime, parent, child)


def collect_slices(runtime, parent, ids):
    targets = dict.fromkeys(ids)
    if not targets:
        return []
    lines = []
    view = project_worker_events(runtime.log.iter_events())
    # A checkpoint can only refer to an earlier owner. Keep unrelated targets
    # in caller order, and collect a requested upstream before its consumers.
    ordered: dict[str, None] = {}
    def enqueue(wid):
        if wid in ordered:
            return
        upstream = (runtime.workers[wid].dispatch_preflight or {}).get("base_owner")
        if upstream in targets:
            enqueue(upstream)
        ordered[wid] = None
    for wid in targets:
        enqueue(wid)
    for wid in ordered:
        runtime._beat(parent.id)
        try:
            outcome = _collect(runtime, parent, runtime.workers[wid], view)
        except (OSError, KeyError, RuntimeError, ValueError, SubprocessError) as exc:
            outcome = f"未合并：{exc}"
        lines.append(f"- {wid}：{outcome}")
    return lines
