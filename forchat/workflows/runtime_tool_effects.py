"""Record check results and invalidate evidence after workspace mutations."""
from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
from subprocess import SubprocessError

from ..check_specs import relative_check_path
from ..command_result import observe_command, observe_environment_blockers, shell_receipt
from ..primitives.check_receipt import bind_check_receipt, effective_check_scope
from ..primitives.git_args import (
    git_failure,
    git_fast_forward_aborted,
    git_query,
    git_scoped_stash_push,
    git_tool_preflight,
    powershell_inspection,
)
from ..primitives.repair_progress import observe_repair_check
from ..primitives.runtime_artifacts import readback_scope
from ..primitives.unscoped_checks import capture_workspace_check
from ..primitives.workspace import worker_workspace
from ..secrets_runtime import redact_secrets
from ..text import clip_text
from ..worktree import git_at
from .delivery.runtime_project_commands import observe_project_commit
from .dispatch_paths import registered_slice
from .integration import integration_problem, observed_goals
from .self_repair import note_repair_action
from .verification_output import verification_output, verify_clean_result
from .visual_evidence import (
    preview_note,
    required_image_problem,
)
from .workflow_gates import development_checks


def update_worker_display(log, worker, _template, args, *, rename_only):
    """Write the current Worker's display fields to the shared event stream."""
    limits = {"name": 60} if rename_only else {"name": 60, "action": 160}
    if set(args) != limits.keys() or any(
        not isinstance(args[key], str) or not args[key].strip()
        or len(args[key] if rename_only else args[key].strip()) > limit
        for key, limit in limits.items()
    ):
        return "错误：只接受 name（1–60 字）" if rename_only else "错误：需要 name（1–60 字）和 action（1–160 字）"
    fields = {key: redact_secrets(" ".join(args[key].split())) for key in limits}
    # Older event readers expect an action even for a rename.
    log.append("worker_status_updated", worker_id=worker.id, delivery=worker.delivery, **{"action": None, **fields})
    from ..powershell_session import worker_shell
    if session := worker_shell():
        session.label = fields["name"]
    return "已更新本轮名称" if rename_only else "已更新本轮名称和动作"


@contextmanager
def observe_tool_execution(runtime, worker, operation, call_event, args, accepted, expected_negative, *, formal=False):
    if operation == "bash":
        observation = observe_command(runtime.log, worker, call_event, accepted, expected_negative=expected_negative)
    elif operation == "run_checks":
        observation = observe_environment_blockers(runtime.log, worker, call_event)
    else:
        with readback_scope(runtime, worker, operation, call_event, args) as execution:
            yield execution
        return
    with observation as execution:
        scope = (verification_output(runtime, worker, operation, execution)
                 if operation == "run_checks" or formal else
                 observe_project_commit(runtime, worker, call_event, args, execution))
        with scope:
            yield execution


def record_observed_tool_effects(runtime, worker, name, result, args, call_event, execution):
    blocker = (execution or {}).get("environment_blocker")
    if name == "run_checks":
        result = verify_clean_result(runtime, worker, result)
    # The requested command never started when the host blocked its prerequisites.
    if call_event.get("trigger") not in ("merge", "preflight") and (name != "bash" or not blocker):
        result = record_tool_effects(runtime, worker, name, result, args, outcome=(execution or {}).get("outcome"),
                                     check_items=(execution or {}).get("check_items"))
    if folder := (execution or {}).get("verification_directory"):
        result += f"\n本次命令的独立记录目录：{folder}。可按需查阅，不提交进 Git。"
    if commit := (execution or {}).get("commit_notice"):
        result += "\n" + commit
    if blocker and (notify := getattr(runtime, "on_environment_blocker", None)):
        if note := notify(worker, blocker, call_event, result):
            result += "\n" + note
    return result


def _failed_check(result: str) -> tuple[str, str]:
    lines = result.splitlines()
    if not lines or not lines[0].startswith("验收总结果：FAIL"):
        return "check_unavailable", result or "检查没有返回结果。"
    failures = []
    for line in lines[1:]:
        if line.startswith("["):  # Per-check stdout/stderr follows the summary.
            break
        if line.startswith("- ") and ": FAIL" in line:
            failures.append(line)
    if failures:
        unavailable = all(": FAIL（" in line for line in failures)
        return "check_unavailable" if unavailable else "check_failed", "\n".join(failures)
    if len(lines) > 1 and "在检查期间发生变化" in lines[1]:
        return "receipt_unavailable", lines[1]
    return "check_failed", result


def _without_git_messages(arguments):
    remaining = []
    iterator = iter(arguments)
    for arg in iterator:
        if arg == "-m":
            if next(iterator, None) is None:
                return None
        else:
            remaining.append(arg)
    return remaining


def _single_ref_merge(operation):
    if operation[:1] != ["merge"] or (arguments := _without_git_messages(operation[1:])) is None:
        return False
    options = {"--no-ff", "--ff", "--ff-only", "--no-commit", "--no-edit", "--quiet", "-q",
               "--no-autostash", "--no-overwrite-ignore"}
    refs = [arg for arg in arguments if arg not in options]
    return len(refs) == 1 and bool(refs[0]) and not refs[0].startswith("-")


def _temporary_branch_deleted(operation, result):
    if len(operation) != 3 or operation[:2] not in (["branch", "-d"], ["branch", "-D"]):
        return False
    branch = operation[2]
    return bool(re.fullmatch(r"tmp/[\w][\w./-]{0,240}", branch) and re.fullmatch(
        rf"Deleted branch {re.escape(branch)} \(was [0-9a-f]{{7,64}}\)\.", result.partition("\n")[0]))


def _message_commit(operation):
    return operation[0] == "commit" and len(operation) >= 3 and _without_git_messages(operation[1:]) == []


def _successful_root_checkout_write(runtime, worker, operation, cwd, result):
    factory = getattr(runtime, "worktree_factory", None)
    if (not operation or operation[0] not in {"merge", "add", "commit"} or not factory or worker.parent_id is not None
            or not result or git_failure(result) or not isinstance(cwd, str)):
        return False
    if operation[0] == "merge" and not _single_ref_merge(operation):
        return False
    if (operation[0] == "commit" and operation[1:] != ["--no-edit"]
            and not _message_commit(operation)):
        return False
    workspace = worker_workspace(runtime, worker)
    try:
        repo = factory.repo.resolve(strict=True)
        return workspace is not None and workspace == repo and (workspace / cwd).resolve(strict=True) == repo
    except (OSError, RuntimeError, ValueError):
        return False


def registered_checkout(factory, root, directory):
    if not relative_check_path(directory) or root is None:
        return None
    candidate = root / directory
    marker = candidate / ".git"
    try:
        target_root = factory.target_root.absolute()
        relative = candidate.relative_to(target_root)
        if (not relative.parts or candidate == root or not candidate.is_relative_to(root)
                or target_root.resolve(strict=True) != target_root
                or candidate.resolve(strict=True) != candidate or marker.resolve(strict=True) != marker):
            return None
        return registered_slice(factory, root, directory)
    except (OSError, RuntimeError, ValueError):
        return None


def _registered_worker_slice(runtime, worker, cwd):
    factory = getattr(runtime, "worktree_factory", None)
    if not factory or not isinstance(cwd, str):
        return None
    binding = getattr(worker, "dispatch_preflight", None) or {}
    target = registered_checkout(factory, factory.repo.resolve(), binding.get("slice_checkout"))
    workspace = worker_workspace(runtime, worker)
    return target if target is not None and workspace is not None and workspace / cwd == target else None


def _successful_slice_path_checkout(runtime, worker, operation, cwd, result):
    if (not result or git_failure(result) or len(operation) < 4 or operation[0] != "checkout" or operation[2] != "--"
            or not re.fullmatch(r"HEAD|[a-f0-9]{7,64}", operation[1])
            or not all(relative_check_path(path) for path in operation[3:])):
        return False
    return _registered_worker_slice(runtime, worker, cwd) is not None


def _explicit_add_paths(operation):
    if (operation[:2] == ["add", "--"] and len(operation) > 2
            and all(relative_check_path(path) and re.fullmatch(r"[\w ./\\-]+", path) for path in operation[2:])):
        return tuple(Path(path) for path in operation[2:])
    return None


def _scoped_receipt_after_slice_index_write(receipt, operation, checkout, add_paths):
    if receipt is None or not receipt.candidates or checkout is None:
        return None
    if _message_commit(operation):
        explicit_paths: tuple[Path, ...] = ()
    elif (operation[:2] == ["commit", "-m"] and len(operation) > 4 and operation[3] == "--"
          and all(relative_check_path(path) and re.fullmatch(r"[\w ./-]+", path)
                  and Path(path).as_posix() == path and not path.startswith("-")
                  for path in operation[4:])):
        explicit_paths = tuple(Path(path) for path in operation[4:])
    elif add_paths is not None:
        explicit_paths = add_paths
    else:
        return None
    if (not receipt.dependencies or not receipt.working_dirs
            or not all(path.is_relative_to(checkout) for path in (*receipt.dependencies, *receipt.working_dirs))):
        return None
    paths = sorted({path.relative_to(checkout).as_posix() for path in receipt.dependencies}
                   | {path.as_posix() for path in explicit_paths})
    try:
        if any((checkout / path).resolve(strict=True) != checkout / path or not (checkout / path).is_file()
               for path in paths):
            return None
        inspection = ("--no-optional-locks", "--literal-pathspecs", "-c", "core.fsmonitor=false")
        staged = git_at(checkout, *inspection, "ls-files", "--stage", "--error-unmatch", "-z", "--", *paths, timeout=15)
        entries = [re.fullmatch(r"(100(?:644|755)) ([0-9a-f]+) 0\t(.+)", row)
                   for row in staged.stdout.rstrip("\0").split("\0")]
        if staged.returncode or not all(entries) or {entry[3] for entry in entries if entry} != set(paths):
            return None
        index = {entry[3]: (entry[1], entry[2]) for entry in entries if entry}
        # Hash literal working bytes. A configured Git clean filter must not run here.
        raw = git_at(checkout, *inspection, "hash-object", "--no-filters", "--", *paths, timeout=15)
        if raw.returncode or raw.stdout.splitlines() != [index[path][1] for path in paths]:
            return None
        if operation[0] == "commit":
            head = git_at(checkout, *inspection, "ls-tree", "-r", "-z", "HEAD", "--", *paths, timeout=15)
            published = {f"{mode} blob {oid}\t{path}" for path, (mode, oid) in index.items()}
            if head.returncode or set(head.stdout.rstrip("\0").split("\0")) != published:
                return None
        return receipt
    except (OSError, RuntimeError, ValueError, SubprocessError):
        return None


def _independent_current_receipt(factory, root, target, receipt, *, excluded_checkout=None):
    binding = getattr(target, "dispatch_preflight", None) or {}
    candidate = registered_checkout(factory, root, binding.get("slice_checkout") or binding.get("tool_directory"))
    # A registered child worktree inside the changed directory has its own index.
    # The changed checkout itself, or a scope enclosing it, needs new evidence.
    if candidate is None or (excluded_checkout is not None and excluded_checkout.is_relative_to(candidate)):
        return False
    pinned = {root / name for name in receipt.references
              if Path(name).parts[:1] == ("forchat-input",) and factory.verified_handoff(Path(name))}
    return (bool(receipt.dependencies) and bool(receipt.working_dirs)
            and all(path.is_relative_to(candidate) for path in (*receipt.dependencies.difference(pinned),
                                                               *receipt.working_dirs))
            and receipt.current())


def record_tool_effects(runtime, worker, name: str, result: str, args: dict | None = None, *,
                        outcome=None, check_items=None) -> str:
    wrote = (name == "write_file" and result.startswith("已写入")) or (
        name == "edit_file" and result.startswith("已编辑")
    )
    worker.write_count += int(wrote)
    capture = name in ("page_screenshot", "page_interact")
    path = (args or {}).get("output" if capture else "path")
    if name == "page_interact" and args and isinstance(args.get("checkpoints"), dict):
        path = tuple(args["checkpoints"]) + ((path,) if path else ())
    named_capture = capture and bool(path) and (result.startswith("网页已截取 ") or "@@IMAGE:" in result)
    if wrote and isinstance(path, str) and path not in worker.written_paths:
        worker.written_paths = [*worker.written_paths[-99:], path]
    template = runtime.wf.workers[worker.template]
    potential_git_write = name == "git"
    git_scope = None
    root_checkout_write = False
    slice_checkout_write = None
    own_index_receipt = None
    scoped_index_add = False
    if potential_git_write:
        operation, rejection = git_tool_preflight((args or {}).get("args"))
        if rejection:
            # Reuse only the rejection emitted before a Git process could start.
            potential_git_write = result != rejection
        else:
            cwd = (args or {}).get("cwd", "")
            # rev-parse is read-only even when its arguments miss the narrower
            # inspection allowlist and Git returns a syntax or revision error.
            potential_git_write = (operation[0] != "rev-parse" and not git_query(operation)
                                   and not git_fast_forward_aborted(operation, result))
            root_checkout_write = _successful_root_checkout_write(runtime, worker, operation, cwd, result)
            if operation[:1] in (["add"], ["commit"]) or _successful_slice_path_checkout(
                runtime, worker, operation, cwd, result
            ):
                git_scope = cwd
            if operation[0] in {"add", "commit"} and result and not git_failure(result):
                add_paths = _explicit_add_paths(operation)
                index_checkout = _registered_worker_slice(runtime, worker, cwd)
                scoped_index_add = index_checkout is not None and add_paths is not None
                own_index_receipt = _scoped_receipt_after_slice_index_write(
                    worker.check_receipt, operation, index_checkout, add_paths)
                if worker.parent_id is not None and (_message_commit(operation) or operation == ["commit", "--no-edit"]):
                    slice_checkout_write = index_checkout
            if worker.parent_id is not None and (
                (git_scoped_stash_push(operation) and result.startswith("Saved working directory and index state "))
                or (_single_ref_merge(operation) and result and (not git_failure(result) or result.startswith("[exit code ")))
                or _temporary_branch_deleted(operation, result)
            ):
                slice_checkout_write = _registered_worker_slice(runtime, worker, cwd)
    potential_shell_write = name == "bash"
    if potential_shell_write and os.name == "nt":
        command = (args or {}).get("command")
        if powershell_inspection(command) and (receipt := shell_receipt(command, {"result": result})):
            potential_shell_write = receipt["exitCode"] != 0
    if wrote or named_capture or potential_git_write or potential_shell_write or name == "run_checks":
        proof_only = named_capture and all(isinstance(p, str) and Path(p).parts[:1] == (".screenshots",)
                                           for p in (path if isinstance(path, tuple) else (path,)))
        if name != "run_checks" and template.required_review and not proof_only:
            runtime.log.append("review_inputs_changed", worker_id=worker.id, delivery=worker.delivery, tool=name)
        _invalidate_workspace_checks(runtime, worker, name, path if wrote or named_capture else None,
                                     git_scope=git_scope, root_checkout_write=root_checkout_write,
                                     slice_checkout_write=slice_checkout_write, own_index_receipt=own_index_receipt,
                                     scoped_index_add=scoped_index_add)
    if name == "run_checks":
        scope = effective_check_scope(worker, template)
        workspace = worker_workspace(runtime, worker)
        passed = result.startswith("验收总结果：PASS")
        observed = observed_goals(check_items)
        missing = integration_problem(runtime, worker, template, scope, observed) if passed else {}
        if missing:
            passed = False
            result = "验收总结果：FAIL\n" + missing["detail"] + "\n" + result.partition("\n")[2]
        workspace_check = (capture_workspace_check(runtime, worker, workspace)
                           if passed and template.require_checks and scope is None else None)
        with runtime._lock:
            receipt = bind_check_receipt(workspace, scope, args or {}, result, observed_cases=observed) if scope else None
            worker.check_receipt = receipt
            worker.workspace_check = workspace_check
            problem = ""
            if passed and scope and receipt is None:
                problem = "本次结果没有匹配声明的回执。用空参数检查当前候选；持续受阻请提交 FAIL 并说明原因。"
            elif passed and template.require_checks and not scope and workspace is not None and workspace_check is None:
                problem = ("脚本通过，但宿主无法核验整个工作区。请通知派发方为切片绑定 check_scope；"
                           "本轮可提交 FAIL 并记录已通过的检查。重复执行同一脚本无法补齐范围。")
                parent = runtime.workers.get(worker.parent_id)
                if parent and parent.status == "running" and worker.missing_scope_delivery != worker.delivery:
                    runtime._queue_input(parent, f"{worker.id} 第 {worker.delivery} 轮的检查脚本通过，"
                                         "缺宿主可核验的范围。请处理检查脚本和候选文件的范围绑定，"
                                         "并行继续其他工作；重复派原脚本、补截图或改报告均无法解阻。",
                                         sender=worker.id)
                worker.missing_scope_delivery = worker.delivery
            else:
                worker.missing_scope_delivery = 0
            worker.checks_passed = passed and not problem
            diagnostic = missing
            if not worker.checks_passed and not missing:
                reason, detail = ("receipt_unavailable", problem) if problem else _failed_check(result)
                from ..check_evidence import read_check_evidence
                failures = (read_check_evidence(result) or {}).get("failed", [])
                diagnostic = {"reason": reason, "detail": clip_text(detail, 1600, "检查说明"), "failed_checks": failures}
            checked = [c.get("name") or c.get("script") for c in (args or {}).get("checks", []) if isinstance(c, dict)]
            if check_items:
                checked = [item["name"] for item in check_items]
            if development_checks(runtime.wf, template):
                diagnostic["development"] = True
            runtime.log.append("checks_result", worker_id=worker.id, delivery=worker.delivery, check_names=checked,
                               passed=worker.checks_passed, scoped=receipt is not None,
                               **({"items": check_items} if check_items else {}),
                               **diagnostic, **({"receipt": receipt.state()} if receipt else {}))
        observe_repair_check(runtime, worker, result)
        if worker.checks_passed:
            images = [(c["name"], c["required_image"]) for c in (worker.dispatch_preflight or {}).get("acceptance_cases", [])
                      if "required_image" in c]
            if images and required_image_problem(runtime, worker) is None:
                result += "\n本轮实拍和读图已匹配当前候选。核对效果后可直接报告，无须重复截图或检查。"
            elif images:
                result += ("\n已通过脚本检查。browser 操作结束自动截图。正式取证把验收项原名直接填入 checkpoints，"
                           f"例如 {json.dumps({'checkpoints':images[0][0]},ensure_ascii=False)}。"
                           "同一画面对应多个目标可填名称数组。仅需记录中间画面时指定动作序号。"
                           "已经核对过同一候选和图像时直接报告，无须重跑。\n"
                           + "\n".join(f"- {name}: {path}" for name, path in images))
                result += preview_note(runtime, worker, images)
        if problem:
            result += "\n报告门禁：" + problem
            if workspace_check is None and scope is None and worker.parent_id and template.self_repair:
                result += ("\n完成其余可执行项后提交 FAIL，保留所有 unresolved，并填写 blocker。"
                           "evidence_quote 可逐字引用「脚本通过，但宿主无法核验整个工作区」，"
                           "resume_when 写派发方补齐哪些脚本和候选。本地反复测试无法改变宿主授权。")
    if name == "repo_hygiene":
        worker.hygiene_passed = result.startswith("HYGIENE PASS")
        runtime.log.append("hygiene_result", worker_id=worker.id, passed=worker.hygiene_passed)
    note_repair_action(worker, name, result, outcome)
    return result


def _invalidate_workspace_checks(runtime, worker, tool: str, path=None, *, git_scope=None,
                                 root_checkout_write=False, slice_checkout_write=None, own_index_receipt=None,
                                 scoped_index_add=False) -> None:
    with runtime._lock:
        changed = worker_workspace(runtime, worker)
        try:
            paths = path if isinstance(path, tuple) else (path,)
            changed_files = {(changed / p).resolve() for p in paths if changed is not None and isinstance(p, str)}
            checkout = (changed / git_scope).resolve() if changed is not None and isinstance(git_scope, str) else None
        except (OSError, RuntimeError, ValueError):
            changed_files = set()
            checkout = None
        isolated_git = (changed is not None and checkout is not None and checkout != changed and checkout.is_relative_to(changed)
                        and (checkout / ".git").is_file())
        for target in runtime.workers.values():
            checked = worker_workspace(runtime, target)
            if changed is not None and checked is not None and not (
                changed.is_relative_to(checked) or checked.is_relative_to(changed)
            ):
                continue
            receipt = target.check_receipt
            if (isolated_git and target.id != worker.id and receipt is not None
                    and all(not dependency.is_relative_to(checkout) for dependency in receipt.dependencies)
                    and receipt.current()):
                continue
            target.hygiene_passed = None
            if tool == "run_checks":
                continue  # Reports revalidate the checked files against current bytes.
            keep = receipt is not None and bool(changed_files) and changed_files.isdisjoint(receipt.dependencies)
            if (not keep and tool in ("page_screenshot", "page_interact") and changed_files
                    and receipt is not None and target.checks_passed is True):
                # An identical re-capture may have touched a frozen file. Require
                # the complete scope, including scripts and working dirs, to match.
                keep = receipt.current()
            if target.id == worker.id and receipt is not None and receipt is own_index_receipt:
                keep = receipt.current()
            if ((root_checkout_write or slice_checkout_write is not None or scoped_index_add)
                    and target.id != worker.id and receipt is not None):
                # A stage-only add can preserve a review of the same checkout too.
                factory = runtime.worktree_factory
                keep = _independent_current_receipt(factory, factory.repo.resolve(), target, receipt,
                                                    excluded_checkout=slice_checkout_write)
            if tool == "bash" and target.checks_passed is True:
                # Shell effects are opaque. Scoped receipts can check their dependencies
                # now; the PASS gate rechecks an unscoped snapshot against current bytes.
                keep = receipt.current() if receipt is not None else target.workspace_check is not None
            invalidated = target.checks_passed is True and not keep
            if keep and target.checks_passed is True:
                runtime.log.append("checks_preserved", worker_id=target.id, delivery=target.delivery,
                                   by=worker.id, tool=tool)
            if not keep:
                target.checks_passed = None
                target.check_receipt = None
                target.workspace_check = None
            if invalidated:
                runtime.log.append("checks_invalidated", worker_id=target.id, delivery=target.delivery,
                                   by=worker.id, tool=tool)
