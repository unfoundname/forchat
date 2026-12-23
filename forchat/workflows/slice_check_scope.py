"""Freeze a coordinating implementation slice's first local checks."""
from copy import deepcopy
from pathlib import Path
from subprocess import SubprocessError

from ..atomic_file import ordinary_project_file
from ..check_evidence import PREFIX
from ..check_specs import (
    check_key,
    check_scope_problem,
    grouped_scope,
    prepare_check_scope,
    unavailable_files,
)
from ..primitives.check_receipt import (
    effective_check_scope,
    scope_baseline,
)
from ..primitives.workspace import worker_root
from ..secrets_runtime import redact_secrets
from ..worktree import tracked_files_at
from .check_binding import (
    bind_updated_scope,
    changed_baseline_notice,
    check_scope_matches_call,
    needs_slice_check_scope,
    review_candidate_problem,
)
from .delivery.delivery_records import integration_steps
from .delivery.workbench_evidence import clean_workbench_head
from .dispatch_acceptance import prepare_cases
from .dispatch_inventory import check_declared_checks
from .dispatch_paths import bind_slice_check_scope, local_baselines, registered_slice
from .dispatch_plan import integration_cases
from .followup_scope import previous_checks
from .runtime_dispatch_specs import DISPATCH_PROPERTIES, requirement_cases_spec
from .slice_reconciliation import before_integration
from .verification_probes import bind_probes, corrected_probes, pin_probes
from .workflow_gates import development_checks


class CheckRequestError(ValueError):
    def __init__(self, reason, message):
        self.reason = reason
        super().__init__(message)


def prepare_bound_check(runtime, worker, template, submitted, plan):
    """Resolve one check request without returning early outside the tool journal."""
    args = dict(submitted)
    exclusions = args.pop("slice_exclusions", [])
    if not isinstance(exclusions, list) or not all(isinstance(i, dict) for i in exclusions):
        raise CheckRequestError("slice_reconciliation", "错误：slice_exclusions 需要逐提交的决定数组")
    if not development_checks(runtime.wf, template):
        if problem := before_integration(runtime, worker, exclusions):
            raise CheckRequestError("slice_reconciliation", "错误：" + problem)
    scope = effective_check_scope(worker, template)
    if not scope:
        return args, None
    root = worker_root(worker, runtime.workspace)
    if problem := review_candidate_problem(worker, root):
        raise CheckRequestError("candidate_changed", problem)
    if args and not check_scope_matches_call(scope, args):
        raise CheckRequestError("check_scope", "错误：run_checks 参数与工作流验收声明不匹配，请传空对象。")
    pinned = (worker.dispatch_preflight or {}).get("check_scope_baseline")
    if pinned and scope_baseline(root, scope) != pinned:
        try:
            refreshed = refresh_merged_baseline(runtime, worker, template)
        except (ValueError, RuntimeError, OSError, SubprocessError) as exc:
            raise CheckRequestError("check_scope_baseline", f"错误：无法核验已合入的检查修订，{exc}") from exc
        if not refreshed:
            raise CheckRequestError("check_scope_baseline", changed_baseline_notice(template, worker))
        pinned = worker.dispatch_preflight["check_scope_baseline"]
    if plan and pinned and template.defer_acceptance:
        try:
            scope = plan.include_late_outputs(runtime, worker, scope, pinned)
        except (OSError, ValueError, RuntimeError) as exc:
            raise CheckRequestError("check_scope", f"错误：无法加入新交付文件，{exc}") from exc
    return scope, pinned


def add_check_targets(checks):
    checks["items"]["properties"]["covers"] = {
        "type":"array", "minItems":1, "uniqueItems":True, "items":{"type":"string"},
        "description":"列出本检查实际断言的验收目标原名。多项检查可覆盖同一目标，使用不同的检查名和入口或参数。"}


def slice_check_plan_spec(*, inherited=False, allow_additions=False, grouped=False):
    fields = ["check_scope"] if inherited else ["check_scope", "acceptance_cases"]
    properties = {key: deepcopy(DISPATCH_PROPERTIES[key]) for key in fields}
    if grouped:
        checks = properties["check_scope"]["properties"]["checks"]
        add_check_targets(checks)
        checks["description"] = "优先复用已有脚本。一项用 name 对应目标，多项用 covers。"
    if allow_additions:
        properties["acceptance_cases"] = requirement_cases_spec(
            "首次整合可补充新的检查项。派工时固定的验收项自动保留，不需要重写。")
    return {"description": "使用现有已提交的检查脚本与基准，冻结本需求验收范围。"
                           "用 covers 覆盖全部非图像项，同一入口仅列一次。图像项另用 browser 实测。"
                           "依赖安装在自测或交付命令里执行。文档列入 candidate_files，不能当脚本执行。",
            "parameters": {"type": "object", "additionalProperties": False,
                           "required": fields, "properties": properties}}


def _check_tree(runtime, worker):
    project = runtime.workspace.root
    directory = (worker.dispatch_preflight or {}).get("slice_checkout")
    factory = runtime.worktree_factory
    if not factory:
        raise ValueError("验收须在本实例的原 Git 工作树授权范围内绑定")
    if directory and worker.scope == [directory]:
        return directory, registered_slice(factory, project, directory)
    if worker.parent_id is None and not worker.scope and project == factory.repo:
        return ".", project
    raise ValueError("验收目录与派单不符")


def _resolve_scope(runtime, worker, template, declared, cases, directory, tree, *, probes=None):
    project = runtime.workspace.root
    binding = worker.dispatch_preflight or {}
    local = development_checks(runtime.wf, template)
    if local or template.defer_acceptance:
        declared = prepare_check_scope(declared, tree, targets=cases if template.defer_acceptance else None,
                                       local=local, checkout=directory)
    if local and isinstance(declared, dict) and "candidate_files" not in declared:
        checks = declared.get("checks")
        if isinstance(checks, list):
            scripts = [item.get("script") for item in checks if isinstance(item, dict)]
            changed = [p for p in worker.written_paths if (runtime.workspace.root / p).is_file()]
            declared = {**declared, "candidate_files": changed or scripts}
    if problem := check_scope_problem(declared):
        raise ValueError(problem)
    if (probes is not None and template.coordination_only and template.defer_acceptance
            and binding.get("integration_base")):
        declared = bind_probes(runtime, worker, declared, binding["integration_base"], probes)
    if template.defer_acceptance:
        declared = grouped_scope(declared)
    scope = bind_slice_check_scope(declared, cases, directory, runtime.worktree_factory)
    inherited = {check_key(item) for item in binding.get("checks", [])}
    if not inherited <= {check_key(item) for item in scope["checks"]}:
        raise ValueError("冻结范围须包含原派发的必需检查")
    bound_paths = [*local_baselines(runtime.worktree_factory, scope), *scope["candidate_files"],
                   *(item["cwd"] for item in scope["checks"])]
    for path in bound_paths:
        resolved = (project / path).resolve()
        if not resolved.is_relative_to(tree) or ".worktrees" in resolved.relative_to(tree).parts:
            raise ValueError("检查输入和候选必须在自己的工作树内")
    if blocked := check_declared_checks(project, scope["checks"], runtime.guard, worker.scope,
                                         "run_checks" in runtime.external, scope):
        raise ValueError(f"检查无法执行 {blocked[0]}：{blocked[1]}")
    return scope


def partial_development_checks(runtime, worker, template, args):
    """Run valid siblings as diagnostics only. Never shrink the approved scope."""
    if (not development_checks(runtime.wf, template) or not isinstance(args, dict)
            or worker.report or "run_checks" not in template.tools):
        return None
    declared = args["check_scope"] if set(args) == {"check_scope"} else args
    items = declared.get("checks") if isinstance(declared, dict) else None
    if not (isinstance(items, list) and len(items) > 1
            and all(isinstance(c, dict) and c.get("parallel") is True for c in items)):
        return None
    binding = worker.dispatch_preflight or {}
    cases = binding.get("acceptance_cases")
    if not cases or binding.get("checks"):
        return None
    valid, unavailable = [], {}
    try:
        directory, tree = _check_tree(runtime, worker)

        def resolve(group):
            return _resolve_scope(runtime, worker, template, {**declared, "checks": group}, cases, directory, tree)

        for index, item in enumerate(items):
            try:
                resolve([item])
            except (ValueError, RuntimeError, OSError, SubprocessError) as exc:
                name = item.get("name") or item.get("script") or f"#{index + 1}"
                unavailable[index] = {"name": redact_secrets(str(name)), "status": "not_run", "exit_code": None,
                                      "error": redact_secrets(str(exc).removeprefix("第 1 项 "))[:450], "elapsed_ms": 0}
            else:
                valid.append(item)
        if valid and unavailable:
            return resolve(valid), unavailable
    except (ValueError, RuntimeError, OSError, SubprocessError):
        pass
    return None


def partial_check_result(result, execution, unavailable):
    """A partial batch can guide a repair but can never publish a check receipt."""
    rows = execution.setdefault("check_items", [])
    lines = ["验收总结果：FAIL", "以下独立检查未执行，修正后须重新提交完整批次。"]
    for index, issue in unavailable.items():
        rows.insert(index, issue)
        lines.append(f"- {issue['name']}: FAIL（{issue['error']}）")
    lines.append("其余检查的运行结果如下。")
    observations = result.splitlines()
    if result.startswith("验收总结果："):
        observations = observations[1:]
    lines.extend(line for line in observations if not line.startswith(PREFIX))
    return "\n".join(lines)


def validate_candidate_paths(project, scope, cases=()):
    # Screenshots are collected after checks. Ordinary sources and work products
    # must already exist when the coordinator supplies the initial file list.
    deferred = {case["required_image"] for case in cases if case.get("required_image")}
    paths = [path for path in scope["candidate_files"] if path not in deferred]
    if problem := unavailable_files(project, paths):
        raise ValueError("候选文件尚未就绪，未冻结验收范围。请更正清单或先完成必要构建，无需为路径笔误新增文件" + problem)


def bind_slice_check_plan(runtime, worker, template, args):
    local = development_checks(getattr(runtime, "wf", None), template)
    if not local and not needs_slice_check_scope(template, worker):
        return "错误：该验收范围已冻结或不允许自行绑定。按派发范围用 run_checks({})。"
    binding = worker.dispatch_preflight or {}
    if "check_scope" not in args or set(args) - {"check_scope", "acceptance_cases"}:
        return "错误：冻结检查只接受 check_scope 和 acceptance_cases。"
    try:
        declared = args["check_scope"]
        if local and declared == {}:
            declared = previous_checks(worker)
            if not declared:
                raise ValueError("首次自测请提供要运行的 checks")
        cases = integration_cases(template, worker, args.get("acceptance_cases"))
        args = {**args, "acceptance_cases": cases}
        if not isinstance(cases, list) or not cases:
            raise ValueError("须提供非空的 acceptance_cases")
        project = runtime.workspace.root
        directory, tree = _check_tree(runtime, worker)
        probes: dict = {}
        scope = _resolve_scope(runtime, worker, template, declared, cases, directory, tree, probes=probes)
        if local:
            # Development results describe bytes on disk, not a Git commit.
            baseline = scope_baseline(project, scope)
            if not baseline:
                raise ValueError("检查文件或参考文件不可读")
            if scope == worker.check_scope and baseline == binding.get("check_scope_baseline"):
                return None
        else:
            commit = clean_workbench_head(runtime.worktree_factory, tree)
            if probes and binding["integration_base"] != commit:
                raise ValueError("整合版本已变化，须在当前提交上重新核验临时检查")
            _require_committed_checks(runtime.worktree_factory, tree, commit, scope, probes,
                                      verifying=binding.get("verify_existing"))
            plan = prepare_cases(args, "states", worker, scope, project, runtime.guard, worker.scope,
                                 grouped=template.defer_acceptance)
            cases, baseline = plan["acceptance_cases"], plan["check_scope_baseline"]
            if template.coordination_only and template.defer_acceptance:
                validate_candidate_paths(project, scope, cases)
        updates = pin_probes(runtime, worker, scope, probes)
        with runtime._lock:
            if not local and not needs_slice_check_scope(template, worker):
                raise ValueError("验收范围已经绑定，请直接用原范围复验")
            bind_updated_scope(runtime, worker, project, scope, cases, expected_baseline=baseline,
                               reason="development_check" if local else "slice_bootstrap", binding_updates=updates)
    except (OSError, RuntimeError, ValueError, SubprocessError) as exc:
        if local:
            return f"错误：无法执行本地自测，{exc}"
        hint = ""
        if binding.get("verify_existing"):
            owner = next((w.id for w in list(runtime.workers.values()) if w.parent_id == worker.id
                          and (w.dispatch_preflight or {}).get("verify_existing")), "原负责人")
            hint = (f"\n缺少检查时用 send 让 {owner} 在自己的 .evidence/ 编写脚本，用 run_checks 自测，"
                    "脚本列入 candidate_files 和 artifacts。主控用回执中 .worktrees/ 开头的完整脚本路径，"
                    "省略 cwd，args 只填脚本参数。不要复制到整合根或提交。")
        return f"错误：无法冻结本切片的验收范围：{exc}" + hint
    if local or all((project / path).is_file() for path in scope["candidate_files"]):
        return None  # Continue through ordinary scoped run_checks admission.
    return "已冻结本切片的验收范围。先完成候选，再用 run_checks({}) 执行已有检查。"


def _require_committed_checks(factory, tree, commit, scope, probes=(), *, verifying=False):
    project = factory.repo
    paths = [*local_baselines(factory, scope), *(c["script"] for c in scope["checks"] if c["script"] not in probes)]
    local = list(dict.fromkeys((project / path).relative_to(tree).as_posix() for path in paths))
    if not commit or any(ordinary_project_file(tree, Path(path)) is None for path in (*local, *probes)):
        raise ValueError("检查脚本和基准须是当前干净提交中的普通文件")
    if not local:
        return
    committed = tracked_files_at(tree, commit, local)
    if missing := [p for p in local if p not in committed]:
        if verifying:
            raise ValueError("只读复验不会接收新提交。请用原版入口，或原负责人自测回执中的完整脚本路径。待核对："
                             + "、".join(missing[:6])[:400])
        raise ValueError("先提交检查脚本和基准，再冻结验收范围。待核对：" + "、".join(missing[:6])[:400]
                         + "。只读复验优先复用现有入口。临时脚本只能使用同版直属负责人已自测并交回的原工作树完整路径。")


def refresh_merged_baseline(runtime, worker, template):
    """A new merge or a fresh same-candidate probe can supply a corrected check."""
    if not (template.defer_acceptance and (worker.dispatch_preflight or {}).get("integration_base")):
        return False
    merges = integration_steps(runtime, worker)
    if not merges and not worker.dispatch_preflight.get("probe_inputs"):
        return False
    approved = merges[-1]["target"] if merges else worker.dispatch_preflight["integration_base"]
    rebind_requirement_checks(runtime, worker, approved)
    return True


def rebind_requirement_checks(runtime, worker, approved):
    """Approve new bytes at the same paths. Never accept a replacement scope or cases."""
    preflight = worker.dispatch_preflight or {}
    scope = worker.check_scope
    factory = runtime.worktree_factory
    if (not factory or not runtime.workspace or not scope or not preflight.get("check_scope_baseline")
            or not preflight.get("acceptance_cases") or not isinstance(approved, str) or not approved):
        raise ValueError("仅能按明确的 Git 提交更新本需求已冻结的检查")
    project = runtime.workspace.root
    _, tree = _check_tree(runtime, worker)
    baseline = scope_baseline(project, scope)
    if not baseline or baseline == preflight["check_scope_baseline"]:
        raise ValueError("检查基准缺失或未发生变化，请核对原文件并用 run_checks({}) 复验")
    current = clean_workbench_head(factory, tree)
    if not current:
        raise ValueError(f"check_revision 无法绑定，{worker.id} 的工作树有未提交的改动或不可读取")
    if approved != current:
        raise ValueError(f"check_revision 必须指向 {worker.id} 本轮工作树的完整提交 {current}。"
                         "请核对检查脚本和断言后再批准这个版本。")
    changes = corrected_probes(runtime, worker, scope, approved)
    approved_probes = preflight["probe_inputs"] if changes else ()
    _require_committed_checks(factory, tree, approved, scope, approved_probes, verifying=preflight.get("verify_existing"))
    updates = pin_probes(runtime, worker, scope, changes)
    bind_updated_scope(runtime, worker, project, scope, preflight["acceptance_cases"],
                       reason="requirement_check_revision", expected_baseline=baseline,
                       binding_updates={"approved_check_commit":approved, **updates})
    runtime.log.append("review_inputs_changed", worker_id=worker.id, delivery=worker.delivery,
                       tool="check_revision")


def refresh_review_baseline(runtime, reviewer):
    parent = runtime.workers.get(reviewer.parent_id)
    if not parent or runtime.wf.workers[parent.template].dispatch_acceptance != "requirement":
        return
    source, target = parent.dispatch_preflight or {}, reviewer.dispatch_preflight or {}
    baseline = source.get("check_scope_baseline")
    previous = reviewer.check_scope
    current = parent.check_scope
    if baseline == target.get("check_scope_baseline") and previous == current:
        return
    # The host may only extend the frozen candidate with newly approved
    # delivery outputs. Cases, checks, baselines and existing paths stay bound.
    old_files = (previous or {}).get("candidate_files", [])
    new_files = (current or {}).get("candidate_files", [])
    added = set(new_files) - set(old_files)
    if (not baseline or not parent.check_receipt or not parent.check_receipt.current()
            or parent.check_receipt.baseline != baseline or not current or not previous
            or new_files[:len(old_files)] != old_files or not added <= set(source.get("additional_outputs", []))
            or current != {**previous, "candidate_files": new_files}
            or source.get("acceptance_cases") != target.get("acceptance_cases")):
        raise ValueError("独验须沿用本轮已通过的检查范围和全部验收项")
    bind_updated_scope(runtime, reviewer, runtime.workspace.root, deepcopy(current), target["acceptance_cases"],
                       reason="review_check_revision", expected_baseline=baseline)
