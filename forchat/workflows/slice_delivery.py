"""Bind an implementation assignment and its sign-off to the same project checkout."""
import re
from pathlib import Path
from subprocess import SubprocessError

from ..atomic_file import ordinary_project_file
from ..check_evidence import file_fingerprints
from ..check_specs import relative_check_path
from ..node_check_entries import local_check_config
from ..primitives.workspace import check_declared_paths
from ..worktree import ignored_paths
from .command_scope import parse_command_scope
from .delivery.release_notes import readme_change_problem
from .dispatch_paths import local_baselines, registered_slice
from .page_check_routing import selects_page_owner
from .slice_reconciliation import before_integration
from .verification_output import private_evidence
from .workflow_gates import deferred_acceptance


def _unparameterized_checks(scope, tree):
    entries = set()
    for check in (scope or {}).get("checks", []):
        script = Path(check["script"])
        cwd = Path(check.get("cwd") or ".")
        if not check.get("args") and script.is_relative_to(tree) and cwd.is_relative_to(tree):
            entries.add((script.relative_to(tree), cwd.relative_to(tree)))
    return entries


def slice_binding(runtime, template, project, paths, args, parent_tree=None, parent_scope=None, *,
                  existing_only=False, layout_only=False, checkpoint=None):
    if not template.implementation_worktree:
        return {}
    factory = runtime.worktree_factory
    if not factory:
        if runtime.workspace and runtime.workspace.private_workers_root is not None:
            raise ValueError("项目缺少可用的 Git 工作树起点；先在项目中准备受控基准提交。")
        return {}
    container = project / parent_tree / ".worktrees" if parent_tree else factory.target_root
    if len(paths) != 1:
        raise ValueError(f"实现切片的 paths 须授权一个完整的独立工作树，位于 {container}。")
    checkout = (project / paths[0]).resolve()
    if checkout.parent != container.absolute() or not checkout.is_relative_to(factory.target_root.absolute()):
        raise ValueError(f"派单请省略 paths；宿主会在 {container} 下分配独立工作树。")
    scope = args.get("check_scope", {})
    if isinstance(scope, dict):
        outputs = args.get("required_outputs", [])
        if not isinstance(outputs, list):
            raise ValueError("required_outputs 须为工作树内的路径数组。")
        locations = [*outputs, *scope.get("candidate_files", [])]
        for check in scope.get("checks", []):
            if isinstance(check, dict):
                locations.extend([check.get("cwd", "."), check.get("script", "")])
        if any(not isinstance(path, str) or not (project / path).resolve().is_relative_to(checkout)
               for path in locations):
            raise ValueError("实现切片的输出、候选、检查脚本和检查 cwd 须指向自己的工作树。")
    origin = project / parent_tree if parent_tree else project
    if getattr(template, "shared_check_script", ""):
        owner = args.get("dedupe_key")
        problems = []
        foreign = set(scope.get("candidate_files", [])) - set(args.get("required_outputs", []))
        if foreign:
            problems.append("单页候选须由本负责人交付。共享输入列入 baseline_files，跨页结果交统筹：" + "、".join(sorted(foreign)))
        if any(not isinstance(case, dict) or not owner or case.get("owners") != [owner]
               for case in args.get("acceptance_cases") or []):
            problems.append(f"单页用例须声明 owners={ [owner] }；跨页功能由统筹绑定到自己的 check_scope。")
        for check in scope.get("checks", []):
            if Path(check["script"]).as_posix().endswith("/" + template.shared_check_script):
                if not selects_page_owner(check.get("args") or [], owner):
                    problems.append(f"共享入口须用 --owner {owner} 选择本切片断言。仅按整页路由取证属于统筹。")
                    break
        duplicates = (_unparameterized_checks(scope, checkout.relative_to(project))
                      & _unparameterized_checks(parent_scope, Path(parent_tree or ".")))
        if duplicates:
            scripts = "、".join(sorted({script.as_posix() for script, _ in duplicates}))
            problems.append(f"页面派工重复绑定了统筹的整体验收 {scripts}。请保留页面场景和本页专属检查，将整体检查留在整合后执行。")
        if problems:
            raise ValueError("\n".join(problems))
    if layout_only:
        return {}
    base, origin_branch = factory.position(origin)
    if checkpoint:
        base = checkpoint["head"]
    if existing_only:
        factory.validate_bound(str(checkout.relative_to(factory.target_root)), checkout)
    else:
        factory.ensure_slice(checkout, origin, base=base)
    if checkpoint and factory.revision(checkout) != base:
        raise ValueError("下游工作树起点与选定的中间提交不一致")
    if not factory.integrated(base, checkout):
        raise ValueError("指定的旧树缺少当前基准。保留已有提交和修改，省略 paths 并提交切片内相对路径，宿主将分配新树。")
    return {"slice_checkout": checkout.relative_to(project).as_posix(),
            "slice_base": base, "slice_branch": factory.branch(checkout),
            "origin_checkout": parent_tree or ".", "origin_branch": origin_branch,
            **({"base_owner":checkpoint["owner"]} if checkpoint else {})}


def _report_slice_aliases(runtime, worker, root, declared, references, source_commit):
    binding = worker.dispatch_preflight or {}
    checkout = binding.get("slice_checkout")
    factory = runtime.worktree_factory
    if (not factory or not relative_check_path(checkout) or worker.scope != [checkout]
            or root != getattr(runtime.workspace, "root", None) or Path(checkout).parts[:1] != (".worktrees",)):
        return {}
    tree = Path(checkout)
    aliases, additional = {}, {}
    for value in references:
        path = Path(value)
        if (not relative_check_path(value) or value != path.as_posix() or ":" in value
                or path in declared or value in worker.artifacts):
            continue
        local = path.relative_to(tree) if path.is_relative_to(tree) else path
        if (".worktrees" in local.parts or local.parts[:1] in ((".git",), ("artifacts",), ("forchat-input",))):
            continue
        name = (tree / local).as_posix()
        if declared.get(tree / local) == name:
            aliases[value] = name
        else:
            additional[value] = (name, local.as_posix())
    if not aliases and not additional:
        return {}
    try:
        bound = registered_slice(factory, root, checkout)
    except (OSError, ValueError, RuntimeError):
        return {}
    base = binding.get("slice_base", "")
    if additional and isinstance(base, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base):
        try:
            head = factory.delivery_revision(bound, [])
            if (not source_commit or source_commit == head) and factory.contains(base, head, bound):
                changed = factory.commit_paths(bound, head, base=base)
                aliases.update({value: name for value, (name, local) in additional.items() if local in changed})
        except (OSError, ValueError, RuntimeError, SubprocessError):
            pass
    result = {}
    for value, name in aliases.items():
        try:
            if (ordinary_project_file(root, Path(name)) is not None
                    and not check_declared_paths(root, [name], runtime.guard, worker.scope)):
                result[value] = name
        except (OSError, ValueError, RuntimeError):
            continue
    return result


def report_artifact_paths(runtime, worker, root, outputs, references, *, source_commit=""):
    """Resolve declared outputs and verified extra files from the assigned Git slice."""
    declared = {Path(path): path for path in outputs}
    values = [raw.replace("\\", "/") for raw in references]
    aliases = (_report_slice_aliases(runtime, worker, root, declared, values, source_commit)
               if len(declared) == len(set(outputs)) else {})
    paths, extras = [], []
    for raw, value in zip(references, values):
        if value in worker.artifacts:
            paths.append(value)
        elif relative_check_path(value) and Path(value) in declared:
            paths.append(declared[Path(value)])
        elif value in aliases:
            paths.append(aliases[value])
        else:
            extras.append(raw)
    return paths, extras


def slice_commit(runtime, worker):
    preflight = worker.dispatch_preflight or {}
    if "slice_checkout" not in preflight:
        return ""
    if not runtime.worktree_factory:
        raise ValueError("切片的原 Git 仓库绑定已丢失。")
    root = runtime.workspace.root
    tree = registered_slice(runtime.worktree_factory, root, preflight["slice_checkout"])
    if not runtime.worktree_factory.integrated(preflight["slice_base"], tree):
        raise ValueError(f"切片 HEAD 没有包含派工基准 {preflight['slice_base']}。"
                         "请保留现有改动并核对原分支和提交历史。仅重交报告不能改变基准。"
                         "如因整合历史被改写而无法合入，请把基准与当前提交交回上级核对。")
    outputs = [str((root / path).resolve().relative_to(tree)) for path in preflight.get("outputs", [])]
    deferred = deferred_acceptance(getattr(runtime, "wf", None))
    if deferred and worker.check_scope:
        # Only Git objects are merged. Local self-checks can also inspect existing
        # ignored inputs or private probes on an unchanged source revision.
        scope = worker.check_scope
        offered = (worker.report.delivery_commands if worker.report else
                   worker.report_draft.get("report", {}).get("delivery_commands"))
        generated = {tree / name for entry in (parse_command_scope(offered, delivery=True) if offered else ())
                     for name in entry.outputs}
        files = [path for path in scope["candidate_files"] if root / path not in generated]
        files.extend(local_baselines(runtime.worktree_factory, scope))
        files.extend(check["script"] for check in scope["checks"])
        local = [(root / path).resolve().relative_to(tree).as_posix() for path in files]

        def verified_inputs(revision, missing):
            if (not worker.check_receipt or not worker.check_receipt.current() or set(outputs).intersection(missing)):
                return False
            if not preflight.get("verify_existing"):
                # Local-only scripts and configs remain part of the checked baseline,
                # never a substitute for tracked product files or integrated tests.
                delivered = {root / p for p in scope["candidate_files"]}
                report = worker.report or worker.report_draft.get("report", {})
                artifacts = report.get("artifacts", []) if isinstance(report, dict) else report.artifacts
                delivered.update(base / item for item in artifacts for base in (tree, root))
                missing = [p for p in missing if not private_evidence(p)
                           and not (local_check_config(Path(p)) and tree / p not in delivered)]
                if not missing:
                    return True
            if revision != preflight["slice_base"]:
                return False
            shared = [p for p in missing if not private_evidence(p)]
            if not shared:
                return True
            if any(root / c["script"] == tree / p for p in shared for c in scope["checks"]):
                return False
            origin = root / preflight["origin_checkout"]
            if (ignored_paths(tree, shared) != set(shared) or ignored_paths(origin, shared) != set(shared)
                    or runtime.worktree_factory.revision(origin) != revision):
                return False
            # Local verification may finish before the parent builds a preview.
            # It cannot substitute for a required input or a published artifact.
            report = worker.report
            artifacts = report.artifacts if report else worker.report_draft.get("report", {}).get("artifacts", [])
            external = {root / p for p in scope.get("baseline_files", [])}
            external.update(tree / p for p in artifacts)
            external.update(root / p for p in artifacts)
            existing = []
            for name in shared:
                try:
                    if not ordinary_project_file(origin, Path(name)):
                        return False
                    existing.append(name)
                except FileNotFoundError:
                    if tree / name in external:
                        return False
            current = file_fingerprints(tree, existing)
            return current is not None and current == file_fingerprints(origin, existing)

        head = runtime.worktree_factory.delivery_revision(
            tree, list(dict.fromkeys([*outputs,*local])), tracked_only=True, verified_inputs=verified_inputs)
    else:
        head = runtime.worktree_factory.delivery_revision(tree, outputs)
    if deferred and not preflight.get("verify_existing"):
        if problem := readme_change_problem(tree,preflight["slice_base"],head):
            raise ValueError(problem)
    if preflight.get("verify_existing") and head != preflight["slice_base"]:
        raise ValueError("原候选复验的工作树出现新提交，禁止合入。请保留原提交，在原版本上取证。")
    return head


def _same_submission(report):
    """Only usage, timestamps and the check's delivery number are incidental."""
    result = {k: v for k, v in report.items() if k not in {"budget", "cost_usd", "created_at"}}
    result["check_receipt"] = {k: v for k, v in report["check_receipt"].items() if k != "delivery"}
    return result


def _already_reviewed(runtime, parent, reviewer, review, child, report):
    """A duplicate, signed leaf delivery is not an edit to the reviewed product."""
    from ..primitives.check_receipt import check_receipt_view

    if (not deferred_acceptance(runtime.wf) or not runtime.wf.workers[parent.template].coordination_only
            or child.delivery < 2 or not report.get("source_commit") or report.get("unresolved")
            or not report.get("check_receipt") or check_receipt_view(child) != report["check_receipt"]
            or not parent.check_receipt.current()):
        return False
    prior, seen_head, start, requested = None, False, False, False
    for order, event in enumerate(runtime.log.iter_events()):
        kind, owner = event["type"], event.get("worker_id")
        if order < review["start_order"]:
            if kind == "report" and owner == child.id:
                prior = event
            if (kind == "slice_merged" and owner == parent.id and event.get("owner") == child.id
                    and event.get("head") == report["source_commit"]):
                seen_head = True
        elif order == review["start_order"]:
            start = kind == "worker_started" and owner == reviewer.id
        elif kind == "worker_followup_requested" and owner == child.id:
            if event.get("sender") != parent.id or event.get("delivery") != child.delivery:
                return False
            requested = True
    if not (prior and start and requested and seen_head and prior.get("delivery") == child.delivery - 1):
        return False
    previous = prior["report"]
    if not previous.get("check_receipt") or _same_submission(previous) != _same_submission(report):
        return False
    factory = runtime.worktree_factory
    try:
        head = slice_commit(runtime, child)
        return (head == report["source_commit"] and factory.integrated(head, runtime.workspace.root))
    except (OSError, RuntimeError, ValueError, SubprocessError):
        return False


def unchanged_parallel_slice(runtime, parent, reviewer, review, child, row, end):
    """A confirmed, unchanged handoff cannot substitute for a new implementation."""
    if (child.parent_id != parent.id or row["status"] != "done"
            or not 0 <= row["done_order"] < row["report_order"]):
        return False
    report = row["report"] or {}
    if report.get("verdict") != "PASS" or any(item.parent_id == child.id for item in runtime.workers.values()):
        return False
    receipt = parent.check_receipt
    if (receipt is None or receipt != reviewer.check_receipt or not review["report"].get("check_receipt")
            or (reviewer.dispatch_preflight or {}).get("review_candidate") != receipt.candidates):
        return False
    if row["delivery"] > 1 and _already_reviewed(runtime, parent, reviewer, review, child, report):
        return True
    if review["report_order"] <= max(end, review["done_order"]):
        return False

    binding = child.dispatch_preflight or {}
    origin = (parent.dispatch_preflight or {}).get("slice_checkout") or "."
    factory = runtime.worktree_factory
    checkout, base = binding.get("slice_checkout"), binding.get("slice_base")
    revision = report.get("slice_revision") or {}
    if (not factory or not relative_check_path(checkout) or not base or child.scope != [checkout]
            or binding.get("origin_checkout") != origin or binding.get("outputs") != []
            or revision.get("checkout") != checkout or revision.get("base") != base
            or revision.get("head") != base or report.get("source_commit") != base):
        return False
    try:
        project = runtime.workspace.root
        target = project / origin
        tree = registered_slice(factory, project, checkout)
        return (tree != target and receipt.workspace == target.resolve()
                and factory.revision(target) == base == factory.delivery_revision(tree, []))
    except (OSError, RuntimeError, ValueError, SubprocessError):
        return False


def delivery_proof(runtime, worker):
    try:
        verified: dict[str, tuple[str, str]] = {}
        if getattr(runtime, "log", None) and (problem := before_integration(runtime, worker, verified=verified)):
            return "", problem
        tree = (worker.dispatch_preflight or {}).get("slice_checkout")
        if worker.parent_id is None or tree:
            signed = [(w.id, w.report.source_commit) for w in list(runtime.workers.values())
                      if (worker.parent_id is None or w.parent_id == worker.id) and w.report and w.report.source_commit]
            if signed and runtime.worktree_factory is None:
                return "", "已签收的切片缺少原 Git 仓库绑定，恢复项目工作树配置后再验收。"
            destination = runtime.workspace.root / tree if tree else None
            excluded = set()
            target = None
            if signed and getattr(runtime, "log", None):
                target = runtime.worktree_factory.revision(destination or runtime.workspace.root)
                excluded = {(e["owner"], e["head"]) for e in runtime.log.query(type="slice_excluded", worker_id=worker.id)
                            if e["target"] == target}
            pending = [(wid, commit) for wid, commit in signed if (wid, commit) not in excluded
                       and verified.get(wid) != (target, commit)
                       and not runtime.worktree_factory.integrated(commit, destination)]
            if pending:
                return "", f"切片提交尚未进入整合 HEAD：{pending}。合并后复验受影响链路。"
        return slice_commit(runtime, worker), ""
    except (OSError, ValueError, RuntimeError, SubprocessError) as exc:
        return "", str(exc)
