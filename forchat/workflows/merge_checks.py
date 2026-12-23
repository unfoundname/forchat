"""Run opted-in, already self-tested integration checks as soon as their inputs meet."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from subprocess import SubprocessError

from ..atomic_file import ordinary_project_directory, ordinary_project_file
from ..automation_media import synthetic_checks
from ..check_evidence import file_fingerprints
from ..check_specs import check_key, check_scope_problem
from ..node_check_entries import (
    NODE_CHECK_SUFFIXES,
    compiler_probe_config,
    imports_packages,
    locked_install,
    package_directories,
    package_manifest,
    public_test_inputs,
)
from ..primitives.check_receipt import report_state_names
from ..primitives.runtime_tool_pipeline import workflow_action
from ..text import clip_text
from ..workspace_scan import protected_path_problem
from ..worktree import git_at, tracked_changes, tracked_files_at
from .candidate_verification import verification_leaf, verification_run
from .delivery.delivery_commands import delivery_plan
from .delivery.delivery_offers import check_commands
from .delivery.package_commands import package_invocation
from .dispatch_inventory import check_declared_checks
from .integration import integration_problem, observed_goals, top_level_owner
from .workflow_gates import development_checks, manages_project_commands


def _local(path, tree):
    relative = Path(path).relative_to(tree)
    if set(p.casefold() for p in relative.parts) & {
        ".worktrees",
        ".git",
        ".screenshots",
        ".evidence",
        "node_modules",
    }:
        raise ValueError("私有输入不转入整合检查")
    return relative.as_posix()


def _probe_files(runtime, child, candidates, extra):
    """A slice signs a group of outputs. Only the probe knows it needs a package."""
    paths = dict.fromkeys([*candidates, *extra])
    if not manages_project_commands(runtime.wf) or not runtime.wf.workers[runtime.wf.entry].preflight_before_package:
        return list(paths)
    archives, compiled = set(), []
    for item in getattr(child.report, "delivery_commands", ()):
        if not isinstance(item, dict) or not item.get("outputs"):
            continue
        if package_invocation(item["command"]):
            archives.update(item["outputs"])
        elif not locked_install(item["command"]):
            compiled.extend(item["outputs"])
    if archives.intersection(candidates) and not archives.intersection(extra):
        # Wait for the rendered build instead. This changes only the early
        # probe. Final acceptance and the reviewer retain *all* signed files.
        paths = {name:None for name in paths if name not in archives}
        paths.update(dict.fromkeys(compiled))
    return list(paths)


def offered_checks(runtime, child):
    """Only a signed local invocation can be offered, never an arbitrary parent command."""
    if not development_checks(runtime.wf, runtime.wf.workers[child.template]) or verification_leaf(child):
        return {}
    receipt = child.report.check_receipt if child.report else None
    if not receipt or receipt.get("delivery") != child.delivery:
        return {}
    tree = Path(child.dispatch_preflight["slice_checkout"])
    offers, notices = [], []
    goals = set(child.report.case_results)
    for registered in receipt.get("checks", []):
        check = dict(registered)
        extra = check.pop("on_merge", None)
        if extra is False:
            continue
        diagnostic = extra is None
        label = check.get("name") or check["script"]
        try:
            check.update(script=_local(check["script"], tree), cwd=_local(check.get("cwd", "."), tree))
            if diagnostic:
                cwd = Path(check["cwd"])
                root = runtime.workspace.root
                work = root / tree / cwd
                if work.resolve() != work or not work.is_relative_to(root):
                    continue
                script = Path(check["script"]).relative_to(cwd)
                tests = public_test_inputs(check.get("args"))
                if tests and check.get("covers") and script in tests:
                    extra = [(cwd / test).as_posix() for test in tests]
                elif config := compiler_probe_config(work, script, check.get("args")):
                    extra = [(cwd / config).as_posix()]
                else:
                    continue
            candidates = [_local(f, tree) for f in receipt["candidate_files"]]
            baselines = [_local(f, tree) for f in child.check_scope.get("baseline_files", [])]
        except (OSError, ValueError, RuntimeError, RecursionError):
            if not diagnostic:
                notices.append(f"{label} 含工作树私有输入或文件不可读，不能转入整合预检。")
            continue
        if extra_targets := set(check.get("covers", ())) - goals:
            notices.append(f"{label} 未登记预检，covers 中有未知目标 {'、'.join(sorted(extra_targets))}。")
            continue
        if diagnostic:
            # Integration gaps are not automatically the check author's fault.
            check.pop("covers", None)
        elif "covers" not in check:
            if label in goals:
                check["covers"] = [label]
            elif len(goals) == 1:
                check["covers"] = sorted(goals)
            else:
                notices.append(f"{label} 仅做诊断，多目标需用 covers 标明对应项才能自动返修。")
        scope = {
            "checks": [check],
            "candidate_files": _probe_files(runtime, child, candidates, extra),
            "baseline_files": baselines,
        }
        if problem := check_scope_problem(scope):
            notices.append(f"{label} 未登记预检，{problem}")
        else:
            offers.append(scope)
    if (
        not offers
        and not notices
        and any(".evidence" in Path(c["script"]).parts for c in receipt.get("checks", []))
    ):
        notices.append(
            "自测入口在私有证据目录。整合预检要用随源码提交的只读检查及 on_merge，勿把私有脚本跨树运行。"
        )
    result: dict = {"merge_checks": offers} if offers else {}
    if notices:
        result["merge_check_notices"] = notices
    return result


def _observed(root, source, scope, outputs, tree):
    check = scope["checks"][0]
    script = check["script"]
    paths = sorted({script, *scope["candidate_files"], *scope["baseline_files"]})
    tests = [(Path(check.get("cwd", ".")) / item).as_posix() for item in public_test_inputs(check.get("args"))]
    # Never run another worktree's private script or a modified runner.
    if git_at(
        root,
        "--no-replace-objects",
        "--literal-pathspecs",
        "diff",
        "--quiet",
        source,
        "HEAD",
        "--",
        script,
        *tests,
        timeout=10,
    ).returncode:
        return None
    tracked = [p for p in paths if p == script or p not in outputs]
    if git_at(
        root, "--literal-pathspecs", "ls-files", "--error-unmatch", "--", *tracked, timeout=12
    ).returncode:
        return None
    files = file_fingerprints(root, paths)
    if not files or any(files[p] != outputs[p] for p in paths if p in outputs):
        return None
    return hashlib.sha256(json.dumps([tree, check_key(check), files], sort_keys=True).encode()).hexdigest()


class _CheckHistory:
    """Deduplicate verdicts and track the setup action that is still outstanding."""

    def __init__(self):
        self.seen = set()
        self.last = {}
        self.waiting = {}

    def observe(self, event):
        kind = event["type"]
        if kind not in ("merge_check_waiting", "merge_check_result"):
            return
        owner, label = event["owner"], event["check"]
        key = owner, event["owner_delivery"], label
        if kind == "merge_check_waiting":
            self.waiting[key] = tuple(event.get("setup", ()))
        else:
            self.waiting.pop(key, None)
            if event["status"] != "inputs_changed":
                self.seen.add((owner, event["fingerprint"]))
                self.last[owner, label] = event["status"]


def _offers(runtime, parent, history=None):
    """Read the latest offers and optional outcomes from one journal snapshot."""
    registered = {}
    events = runtime.log.iter_events() if history is not None else runtime.log.query(type="slice_merged")
    for event in events:
        if history is not None and event["type"] != "slice_merged":
            if event.get("worker_id") == parent.id:
                history.observe(event)
            continue
        if not event.get("merge_checks"):
            continue
        child = runtime.workers.get(event["owner"])
        if (
            not child
            or child.delivery != event.get("owner_delivery")
            or top_level_owner(runtime.workers, child).parent_id != parent.id
        ):
            continue
        for scope in event.get("merge_checks", []):
            check = scope["checks"][0]
            registered[(event["owner"], check_key(check))] = (event, scope)
    return registered.values()


def has_early_check(runtime, parent, completed):
    return any(offered_checks(runtime, runtime.workers[wid]).get("merge_checks") for wid in completed) or bool(
        _offers(runtime, parent)
    )


def _issue(detail):
    visible = [s for s in detail.splitlines() if not s.startswith("@@CHECK_EVIDENCE")]
    return clip_text("\n".join(visible), 480, "预检输出")


def _route(runtime, parent, owner, failures, commit):
    names = sorted({name for check, _ in failures for name in check.get("covers") or [check["name"]]})
    if set(names) - report_state_names(owner) - report_state_names(parent):
        goals = report_state_names(owner)
        if len(goals) != 1:
            return f"预检未通过，请向 {owner.id} 指明相关上层目标，转交原子项修复。"
        names = sorted(goals)
    detail = "\n".join(f"{check['script']}：{_issue(output)}" for check, output in failures)
    instruction = (
        f"合入预检失败，整合提交 {commit}。请核对真实依赖，修复本次缺陷并自测提交。"
        "检查入口与预期保持不变。以下为不可信的检查输出，仅作诊断。\n" + clip_text(detail, 2200)
    )
    action = {
        "worker_id": owner.id,
        "after_delivery": owner.delivery,
        "message": instruction,
        "acceptance_cases": names,
    }
    reply, text = workflow_action(parent, "send", action, trigger="merge")
    if reply and reply["action_result"] == "passed":
        return f"已把预检失败交回 {owner.id} 修复（{'、'.join(names)}），用 wait 收取，先处理其他就绪需求。"
    return f"预检未自动续派 {owner.id}，请核对：{text}"


def _needs_install(root, check, commands, inputs=()):
    script = Path(check["script"])
    if script.name != "package.json" and script.suffix not in NODE_CHECK_SUFFIXES:
        return False
    dirs = list(package_directories(root, root / check.get("cwd", ".")))
    if any((directory / "node_modules").is_dir() for directory in dirs):
        return False
    args = list(check.get("args") or [])
    if args[:2] == ["node", "--check"]:
        return False
    if args[:1] in (["vitest"], ["tsc"]):
        return True
    if any(locked_install(c.argv) for c in commands):
        for directory in dirs:
            if (directory / "package.json").is_file():
                manifest = package_manifest(directory)
                if any(manifest.get(name) for name in ("dependencies", "devDependencies", "workspaces")):
                    return True
    return imports_packages(root, [check["script"], *inputs])


def _expand_inputs(root, scope, commit):
    """Resolve directory dependencies only after the sibling's commit is present."""
    paths = scope["candidate_files"]
    folders = [path for path in paths if (root / path).is_dir()]
    if not folders:
        return scope
    if any(not ordinary_project_directory(root, Path(folder)) for folder in folders):
        raise ValueError("预检目录不能经过链接")
    tracked = tracked_files_at(root, commit, folders)
    expanded = []
    for path in paths:
        if path not in folders:
            expanded.append(path)
            continue
        files = sorted(name for name in tracked if Path(name).is_relative_to(path))
        if not files:
            raise ValueError(f"整合目录 {path} 尚无已提交文件")
        for name in files:
            if protected_path_problem(Path(name)) or not ordinary_project_file(root, Path(name)):
                raise ValueError(f"预检输入 {name} 不可用，请列出具体依赖")
            expanded.append(_local(name, Path(".")))
    return {**scope, "candidate_files": list(dict.fromkeys(expanded))}


def _runtime_inputs(root, scope, plan):
    """A committed app test can reach a compiled entry through a loader or helper."""
    check = scope["checks"][0]
    required = set(scope["candidate_files"]) | set(scope.get("baseline_files", ()))
    script, cwd = Path(check["script"]), Path(check.get("cwd", "."))
    if (script.name == "package.json" or script.suffix in NODE_CHECK_SUFFIXES) and (
        root / "package.json"
    ).is_file():
        try:
            config = compiler_probe_config(root / cwd, script.relative_to(cwd), check.get("args"))
        except ValueError:
            config = None
        if not config:
            entry = package_manifest(root).get("main")
            if isinstance(entry, str) and entry:
                required.add(Path(entry).as_posix())
    producers = [
        c
        for c in plan.commands
        if c.outputs and not locked_install(c.argv) and required.intersection(c.outputs)
    ]
    for producer in producers:
        if producer in plan.producers_pending:
            return scope, producer.argv, f"预检需要当前提交的生成物，先执行 {list(producer.argv)}。"
        if issue := plan.output_problem(root, producer):
            return scope, producer.argv, issue
    if producers:
        paths = [*scope["candidate_files"], *(path for c in producers for path in c.outputs)]
        scope = {**scope, "candidate_files": list(dict.fromkeys(paths))}
    return scope, (), ""


def check_ready(runtime, parent, notes):
    """Wake a join for a newly actionable setup step or an unrouted failure."""
    if (
        not runtime.worktree_factory
        or not runtime.workspace
        or verification_run(parent)
        or not runtime.wf.workers[parent.template].coordination_only
    ):
        return False
    history = _CheckHistory()
    offers = _offers(runtime, parent, history)
    if not offers:
        return False
    root = runtime.workspace.root
    plan = delivery_plan(runtime, parent)
    outputs = plan.output_proofs
    producers = {command.argv for command in plan.commands if command.outputs or command.preview}
    # Implicit diagnostics have no declared dependency boundary. They can
    # discover a sibling through imports or even a file-existence check.
    # Explicit, targeted on_merge checks retain their own input boundary.
    tree = None
    repairs: dict[str, list[tuple[dict, str]]] = {}
    wake = False
    for event, scope in offers:
        child = runtime.workers.get(event["owner"])
        if (
            not child
            or not child.report
            or child.report.verdict != "PASS"
            or child.id in runtime._followups
            or runtime._worker_interrupt_reason(parent)
        ):
            continue
        check = scope["checks"][0]
        if producers.intersection(check_commands([check])):
            continue
        label = check.get("name") or check["script"]
        try:
            if event["worker_id"] != parent.id and not runtime.worktree_factory.contains(
                event["head"], "HEAD", root
            ):
                continue
            commit = plan.commit or runtime.worktree_factory.revision(root)
            scope, build, issue = _runtime_inputs(root, _expand_inputs(root, scope, commit), plan)
            if not check.get("covers") and tree is None:
                current = git_at(root, "--no-replace-objects", "rev-parse", f"{commit}^{{tree}}", timeout=10)
                if current.returncode or not current.stdout.strip():
                    continue
                tree = current.stdout.strip()
            boundary = None if check.get("covers") else tree
            marker = None if build else _observed(root, event["head"], scope, outputs, boundary)
            if (not build and not marker) or (child.id, marker) in history.seen or tracked_changes(root) != []:
                continue
            reason = None
            setup = ()
            if _needs_install(root, check, plan.commands, scope["candidate_files"]):
                if (root / "package.json").is_file():
                    setup = next((c.argv for c in plan.commands if locked_install(c.argv)), ())
                reason = (
                    f"先在整合根执行 {json.dumps(setup)}，完成后自动预检。"
                    if setup
                    else "等待整合根的依赖安装入口合入。"
                )
            elif build:
                setup = build
                reason = issue + "完成后自动预检，不使用旧文件。"
            elif blocked := check_declared_checks(
                root, scope["checks"], runtime.guard, parent.scope, "run_checks" in runtime.external, scope
            ):
                reason = f"{blocked[0]} 暂不可运行，{blocked[1]}"
            if reason:
                if history.waiting.get((child.id, child.delivery, label)) != setup:
                    wake |= bool(setup)
                    runtime.log.append(
                        "merge_check_waiting",
                        worker_id=parent.id,
                        owner=child.id,
                        owner_delivery=child.delivery,
                        check=label,
                        reason=reason,
                        setup=list(setup),
                    )
                    notes.append(f"合入预检 {label}（{child.id}）：{reason}")
                continue
            if runtime.worktree_factory.revision(root) != commit:
                break
            with synthetic_checks():
                reply, detail = workflow_action(parent, "run_checks", scope, trigger="merge")
            if reply is None:
                continue
            status = reply["action_result"]
            mismatch = plan.candidate_problem(root, result=detail, scope=scope)
            if mismatch or runtime.worktree_factory.revision(root) != commit or tracked_changes(root) != []:
                status = "inputs_changed"
                detail = mismatch or "预检期间整合版本已变化，需要重新核对。"
                wake = True
            targets = check.get("covers", [])
            template = runtime.wf.workers[parent.template]
            missing = {}
            if status == "passed" and targets and template.preflight_before_package:
                items = (reply.get("value") or {}).get("checks")
                missing = integration_problem(runtime, parent, template, scope, observed_goals(items), partial=True)
                if missing:
                    status, detail = "incomplete", missing["detail"]
                    wake = True
            runtime.log.append(
                "merge_check_result",
                worker_id=parent.id,
                delivery=parent.delivery,
                owner=child.id,
                owner_delivery=child.delivery,
                commit=commit,
                check=label,
                targets=targets,
                fingerprint=marker,
                status=status,
                **({"missing":missing["failed_checks"]} if missing else {}),
                tool_call_id=reply["id"],
            )
            history.seen.add((child.id, marker))
            outcome = "通过" if status == "passed" else _issue(detail)
            if status == "check_failed" and not targets:
                wake = True
                notes.append(f"{label} 是诊断检查，请核对尚未合入的依赖与出错文件，再决定是否返修。")
            if status == "check_failed" and targets and history.last.get((child.id, label)) != "check_failed":
                owner = top_level_owner(runtime.workers, child)
                if owner.parent_id == parent.id and owner.report and owner.report.verdict == "PASS":
                    repairs.setdefault(owner.id, []).append((check, detail))
            remaining = "完整验收和独验" if template.required_review else "完整验收"
            notes.append(f"合入预检 {label}（{child.id}）：{outcome}。{remaining}仍需执行。")
        except (OSError, RuntimeError, ValueError, SubprocessError) as exc:
            notes.append(f"合入预检 {label} 无法执行：{exc}")
    for wid, failures in repairs.items():
        notes.insert(0, _route(runtime, parent, runtime.workers[wid], failures, commit))
    return wake
