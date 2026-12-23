"""Require installed evidence for complete Heavy runs of registered desktop projects."""
from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path
from subprocess import SubprocessError

from .atomic_file import (
    ordinary_project_directory,
    ordinary_project_file,
    read_regular_file,
    write_atomic_text,
)
from .check_evidence import candidate_fingerprints
from .heavy_native_review import (
    attach_native_review,
    is_native_reviewer,
    native_final_parent,
    require_same_native_candidate,
)
from .installed_binding import read_config, read_workbench_registration, registered
from .installed_evidence import in_run_installed_evidence_problem, installed_evidence_problem
from .primitives import EventLog
from .session_store import SessionStore
from .workflow_package import SAFE_ID
from .worktree import GitWorktreeFactory, git_at, tracked_file_backup

_REQUIREMENT = "installed-release-requirement.json"
_SIGNED = "installed_release_verified"
_PACKAGE_ONLY = "package-only"
_PACKAGE_SIGNED = "package_release_verified"
_DIGEST = re.compile(r"[a-f0-9]{64}")


def _complete_heavy(definition):
    return definition.name == "heavy" and definition.entry == "root"


def _supports_native_review(definition):
    return definition.name == "heavy" and definition.entry in {"root", "delivery_lead"}


def _package_only_policy(directory):
    path = directory / "release-acceptance.json"
    if not path.exists() and not path.is_symlink():
        return False
    try:
        if path.resolve() != path:
            raise ValueError
        record = json.loads(read_regular_file(path, 4096) or b"")
        if record != {"mode": _PACKAGE_ONLY}:
            raise ValueError
    except (OSError, RuntimeError, ValueError, TypeError):
        raise ValueError("项目宿主交付范围不可读或无效") from None
    return True


def pin_installed_release(run, definition, project_memory):
    if not _supports_native_review(definition) or project_memory is None:
        return
    profile, project_id = project_memory
    if not SAFE_ID.fullmatch(project_id):
        raise ValueError("项目安装验收归属无效")
    profile = profile.resolve()
    directory = profile / "project-tasks" / project_id
    if _package_only_policy(directory):
        if not registered(profile, project_id).get("workbench_package"):
            raise ValueError("项目出包与验包要求宿主登记的 Workbench 打包配置")
        write_atomic_text(run / _REQUIREMENT, json.dumps(
            {"profile": str(profile), "project_id": project_id, "mode": _PACKAGE_ONLY},
        ))
        return
    registration = directory / "installed-target.json"
    if not registration.exists() and not registration.is_symlink():
        return
    if not _complete_heavy(definition):
        if "installed_verify" not in definition.workers and not native_final_parent(definition):
            return
        try:
            if not registered(profile, project_id).get("isolated_windows_executor"):
                return
        except (OSError, ValueError, TypeError, KeyError):
            return
    write_atomic_text(run / _REQUIREMENT, json.dumps({"profile": str(profile), "project_id": project_id}))


def _requirement(run, definition):
    if not _supports_native_review(definition):
        return None
    path = run / _REQUIREMENT
    if not path.exists() and not path.is_symlink():
        return None
    data = read_regular_file(path, 4096)
    try:
        record = json.loads(data or b"")
        profile, project_id = record["profile"], record["project_id"]
        if (not Path(profile).is_absolute() or not SAFE_ID.fullmatch(project_id)
                or ("mode" in record and record["mode"] != _PACKAGE_ONLY)):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ValueError("本轮宿主冻结的安装验收要求不可读") from None
    return record


def _project_install_runs(runs, requirement):
    sessions = SessionStore(Path(requirement["profile"]))
    for session in sessions.list_sessions():
        if session.get("project_id") == requirement["project_id"]:
            for run_id in reversed(session.get("run_ids", ())):
                if isinstance(run_id, str) and SAFE_ID.fullmatch(run_id):
                    path = runs / run_id / "installed-project.json"
                    if path.is_file() and path.resolve() == path:
                        yield run_id


def _call_identity(event):
    return tuple(event.get(key) for key in ("worker_id", "delivery", "tool_call_id", "call_ts"))


def _inspected_package(workspace, spec, commit, receipt, observation):
    accepted = observation.get("accepted_command", {})
    argv = json.dumps(spec["command"], ensure_ascii=False, separators=(",", ":"))
    output = spec["output"]
    digest = observation.get("inspected_installer", {}).get(output)
    checkout = Path(accepted.get("checkout", ""))
    if (receipt.get("source_commit") != commit or accepted.get("source_commit") != commit
            or accepted.get("owner") != "owner:build" or accepted.get("case") != "package"
            or accepted.get("command_sha256") != sha256(argv.encode()).hexdigest()
            or accepted.get("outputs") != [output] or not checkout.is_absolute()
            or not checkout.is_relative_to(workspace) or checkout.resolve() != checkout
            or not isinstance(digest, str) or not _DIGEST.fullmatch(digest)):
        return None
    path = (checkout / output).relative_to(workspace).as_posix()
    return (path, digest) if receipt.get("outputs") == {path: digest} else None


def _verified_package_record(run, requirement, workspace, commit, events):
    binding = registered(Path(requirement["profile"]), requirement["project_id"])
    spec = binding.get("workbench_package")
    frozen = read_workbench_registration(run)
    if (not spec or not frozen or Path(frozen["profile"]) != Path(requirement["profile"]).resolve()
            or frozen["installed"]["project_id"] != binding["project_id"]
            or frozen["installed"].get("workbench_package") != spec):
        raise ValueError("本轮缺少宿主绑定的 Workbench 安装器产物")
    _, source, _ = read_config(Path(binding["config"]))
    if workspace not in (source, run.resolve() / "workspace"):
        raise ValueError("本轮安装器不在已绑定的项目工作区")

    observations = {}
    package = None
    verified = False
    for event in events:
        if event["type"] == "command_observations" and event.get("inspected_installer"):
            observations[_call_identity(event)] = event
        if event["type"] == "acceptance_case_failed" and package is not None:
            path, digest, worker, delivery, _ = package
            if event.get("worker_id") == worker and event.get("delivery", 0) >= delivery:
                if event.get("case") == "package" and event.get("source_commit") == commit:
                    package, verified = None, False
                if event.get("case") == "verify" and event.get("inputs", {}).get(path) == digest:
                    verified = False
        if event["type"] != "acceptance_case_passed" or event.get("exit_code") != 0:
            continue
        if event.get("case") == "package" and (observation := observations.get(_call_identity(event))):
            matched = _inspected_package(workspace, spec, commit, event, observation)
            if matched is not None:
                package = (*matched, event["worker_id"], event["delivery"], observation)
                verified = False
        if package is not None and event.get("case") == "verify":
            path, digest, worker, delivery, _ = package
            if (event.get("worker_id") == worker and event.get("delivery", 0) >= delivery
                    and event.get("inputs", {}).get(path) == digest):
                verified = True
    if not verified:
        raise ValueError("本轮缺少同一整合提交的 Workbench 打包与验包回执")
    path, digest, _, _, observation = package
    relative = Path(path)
    if (ordinary_project_file(workspace, relative) is None
            or candidate_fingerprints(workspace, [path]) != {path: digest}
            or ordinary_project_file(workspace, relative) is None):
        raise ValueError("安装器已缺失或与本轮验包摘要不一致")
    return path, digest, observation


def _verified_package(run, requirement, workspace, commit, events):
    path, digest, _ = _verified_package_record(run, requirement, workspace, commit, events)
    return path, digest


def _verified_review_package(run, requirement, workspace, events):
    try:
        commit = _committed_candidate(workspace)
    except ValueError:
        # Untracked evidence in the integration directory does not enter the
        # signed Workbench checkout or installer. Release publication still
        # separately requires the integration directory to be clean.
        tracked = git_at(workspace, "--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=no",
                         timeout=30)
        if tracked.returncode or tracked.stdout:
            raise
        commit = GitWorktreeFactory.revision(workspace)
        package = _verified_package_record(run, requirement, workspace, commit, events)
        checkout = Path(package[2]["accepted_command"]["checkout"])
        if checkout == workspace:
            raise ValueError("试装须使用已提交的整合候选。项目根里的出包文件应由 Git 忽略。") from None
        trees = workspace / ".worktrees"
        if not checkout.is_relative_to(trees):
            raise ValueError("试装须来自与整合提交一致的干净 Workbench 工作树")
        GitWorktreeFactory(workspace, trees).validate_bound(str(checkout.relative_to(trees)), checkout)
        if _committed_candidate(checkout) != commit:
            raise ValueError("试装须来自与整合提交一致的干净 Workbench 工作树")
        return commit, package
    return commit, _verified_package_record(run, requirement, workspace, commit, events)


def stage_workbench_installation(origin, destination, profile, project_id, *, workspace=None):
    """Stage a verified Workbench installer for installation review on the same bytes."""
    from .command_result import read_workbench_installation_manifest
    from .installed_delivery import publish_verified_installer

    if (not SAFE_ID.fullmatch(origin.name) or origin.parent != destination.parent
            or origin.resolve(strict=True) != origin or destination.resolve(strict=True) != destination):
        raise ValueError("Workbench 运行与安装复验须属于同一宿主运行目录")
    binding = registered(profile, project_id)
    if not binding.get("isolated_windows_executor"):
        raise ValueError("本项目尚未登记独立 Windows 执行器")
    _, source, _ = read_config(Path(binding["config"]))
    seeded = origin / "workspace"
    if workspace is None:
        workspace = seeded if (seeded / ".git").exists() else source
    events = EventLog.iter_existing(origin, require_complete=True)
    requirement = {"profile": str(profile), "project_id": project_id}
    commit, (path, digest, observation) = _verified_review_package(origin, requirement, workspace, events)
    manifest = read_workbench_installation_manifest(origin, observation)
    if manifest["source_commit"] != commit or manifest["installer_sha256"] != digest:
        raise ValueError("Workbench 安装清单与签收的提交或安装器不一致")
    artifacts = destination / "artifacts"
    artifacts.mkdir(exist_ok=True)
    filename = f"installer-{digest}.exe" if origin == destination else Path(path).name
    if not (artifacts / filename).exists() or origin != destination:
        publish_verified_installer(workspace, workspace / path, digest, artifacts, filename)
    elif (ordinary_project_file(artifacts, Path(filename)) is None
          or candidate_fingerprints(artifacts, [filename]) != {filename: digest}):
        raise ValueError("已留存的安装包与 Workbench 摘要不一致")
    return {**manifest, "installer": str(artifacts / filename), "candidate": f"{commit[:12]}-{digest[:16]}"}, workspace


def _evidence_problem(runs, requirement, run_id, commit, installer_sha256):
    return installed_evidence_problem(runs, {**requirement, "installed_run_id": run_id}, commit,
                                      installer_sha256=installer_sha256)


def _only_managed_worktrees(workspace):
    root = ordinary_project_directory(workspace, Path(".worktrees"))
    if root is None:
        return False
    listing = git_at(workspace, "worktree", "list", "--porcelain", "-z", timeout=30)
    if listing.returncode:
        return False
    registered = {Path(field.removeprefix("worktree ")) for field in listing.stdout.split("\0")
                  if field.startswith("worktree ")}
    seen = False
    for run_dir in root.iterdir():
        if not SAFE_ID.fullmatch(run_dir.name) or not ordinary_project_directory(root, Path(run_dir.name)):
            return False
        for checkout in run_dir.iterdir():
            if checkout not in registered or not ordinary_project_directory(run_dir, Path(checkout.name)):
                return False
            seen = True
    return seen


def _only_receipt_images(workspace):
    scope = ".forchat-sandbox-tmp"
    status = git_at(workspace, "--no-optional-locks", "status", "--porcelain=v1",
                    "--untracked-files=all", "--", scope, timeout=30)
    changes = status.stdout.splitlines()
    if status.returncode or not changes:
        return False
    for change in changes:
        match = re.fullmatch(r"\?\? (\.forchat-sandbox-tmp/receipt-images/([a-f0-9]{64})\.png)", change)
        if not match:
            return False
        file = ordinary_project_file(workspace, Path(match[1]))
        data = read_regular_file(file, 32 * 1024 * 1024) if file else None
        if not data or not data.startswith(b"\x89PNG\r\n\x1a\n") or sha256(data).hexdigest() != match[2]:
            return False
    return True


def _only_tracked_file_backups(workspace):
    scope = ".forchat-backups"
    status = git_at(workspace, "--no-optional-locks", "status", "--porcelain=v1", "-z",
                    "--untracked-files=all", "--", scope, timeout=30)
    changes = [row for row in status.stdout.split("\0") if row]
    return not status.returncode and bool(changes) and all(
        row.startswith("?? ") and tracked_file_backup(workspace, Path(row[3:])) for row in changes)


def _committed_candidate(workspace):
    commit = GitWorktreeFactory.revision(workspace)
    status = git_at(workspace, "--no-optional-locks", "status", "--porcelain=v1", timeout=30)
    changes = set(status.stdout.splitlines())
    if "?? .worktrees/" in changes and _only_managed_worktrees(workspace):
        changes.remove("?? .worktrees/")
    if "?? .forchat-backups/" in changes and _only_tracked_file_backups(workspace):
        changes.remove("?? .forchat-backups/")
    image_paths = {change for change in changes if change.startswith("?? .forchat-sandbox-tmp/")}
    if image_paths and _only_receipt_images(workspace):
        changes.difference_update(image_paths)
    if status.returncode or changes:
        raise ValueError("安装验收须使用已提交的整合候选。提交实际变更后核对同一提交的安装回执。")
    return commit


def attach_installed_release(runtime):
    requirement = _requirement(runtime.dir, runtime.wf)
    package_only = requirement is not None and requirement.get("mode") == _PACKAGE_ONLY
    final_parent = native_final_parent(runtime.wf)
    attach_native_review(runtime, None if package_only else requirement, stage_workbench_installation,
                         package_only=package_only)
    if requirement is None:
        return runtime

    entry = runtime.wf.workers[runtime.wf.entry]
    target = "final_verify" if final_parent else "installed_verify"
    if not package_only and (final_parent or "installed_verify" in entry.can_spawn):
        previous = runtime.additional_dispatch_check

        def installed_dispatch_ready(template):
            if previous and (problem := previous(template)):
                return problem
            if template != target:
                return None
            workspace = runtime.workspace.root.resolve()
            try:
                _verified_review_package(runtime.dir, requirement, workspace, runtime.log.read())
            except (OSError, RuntimeError, ValueError, KeyError, TypeError, SubprocessError) as exc:
                return f"安装独验须等待当前整合提交的真实打包与验包回执。{exc}。"
            return None

        runtime.additional_dispatch_check = installed_dispatch_ready

    if final_parent and not package_only:
        def final_signoff(worker):
            if worker.template != "final_verify":
                return None
            if not is_native_reviewer(runtime, worker, final_parent=final_parent):
                raise ValueError("安装回执必须由交付阶段中的独立终验签发")
            events = runtime.log.read()
            workspace = runtime.workspace.root.resolve()
            commit, (_, digest, _) = _verified_review_package(runtime.dir, requirement, workspace, events)
            require_same_native_candidate(runtime, worker, commit)
            binding = registered(Path(requirement["profile"]), requirement["project_id"])
            if problem := in_run_installed_evidence_problem(
                runtime.dir, events, binding, commit, digest, worker.id, worker.delivery,
                reviewer_template=worker.template, require_report=False,
            ):
                raise ValueError(problem)
            return next(row["path"] for row in reversed(events) if row["type"] == "installed_case"
                        and row.get("worker_id") == worker.id and row.get("delivery") == worker.delivery
                        and row.get("formal") and row.get("ok") and row.get("installer_sha256") == digest)

        runtime.installed_signoff = final_signoff

    def verify(runtime, worker):
        workspace = runtime.workspace.root.resolve()
        try:
            commit = _committed_candidate(workspace)
        except ValueError as exc:
            if package_only:
                return "出包签收须使用已提交的当前整合候选。"
            return str(exc)
        except (OSError, RuntimeError, SubprocessError):
            return "无法核对出包签收所需的当前整合提交。" if package_only else "无法核对安装验收所需的当前整合提交。"
        runs = runtime.dir.parent.resolve()
        try:
            events = runtime.log.read()
            path, digest = _verified_package(runtime.dir, requirement, workspace, commit, events)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            if package_only:
                return f"当前候选缺少正式的打包与验包回执。{exc}。"
            return f"当前候选缺少已授权隔离 Windows 的安装和首启回执。{exc}。"
        signoff = {"worker_id": worker.id, "delivery": worker.delivery, "source_commit": commit,
                   "installer_sha256": digest, "installer_path": path, "installer_workspace": str(workspace)}
        if package_only:
            runtime.log.append(_PACKAGE_SIGNED, **signoff)
            return ""
        detail = "找不到本项目已登记的安装交付运行"
        frozen = next((row for row in reversed(events) if row["type"] == "installer_frozen"), {})
        reviewer = runtime.workers.get(frozen.get("worker_id"))
        if is_native_reviewer(runtime, reviewer, final_parent=final_parent):
            binding = registered(Path(requirement["profile"]), requirement["project_id"])
            detail = in_run_installed_evidence_problem(
                runtime.dir, events, binding, commit, digest, reviewer.id, reviewer.delivery,
                reviewer_template=reviewer.template)
            if not detail:
                runtime.log.append(_SIGNED, **signoff, installed_run_id=runtime.dir.name,
                                   reviewer_id=reviewer.id, reviewer_delivery=reviewer.delivery,
                                   reviewer_template=reviewer.template)
                return ""
        if final_parent:
            return f"当前交付阶段缺少同一安装包由原终验签发的回执。{detail}。"
        for run_id in dict.fromkeys(_project_install_runs(runs, requirement)):
            if run_id == runtime.dir.name:
                continue
            problem = _evidence_problem(runs, requirement, run_id, commit, digest)
            if not problem:
                runtime.log.append(_SIGNED, **signoff, installed_run_id=run_id)
                return ""
            detail = problem
        return f"当前候选缺少已授权隔离 Windows 的安装和首启回执。{detail}。"

    runtime.root_pass_guard = verify
    return runtime


def require_installed_release(run, definition, root):
    requirement = _requirement(run, definition)
    if requirement is None:
        return
    package_only = requirement.get("mode") == _PACKAGE_ONLY
    signoff_type = _PACKAGE_SIGNED if package_only else _SIGNED
    events = list(EventLog.iter_existing(run, require_complete=True))
    record = next((row for row in reversed(events) if row["type"] == signoff_type
                   and row.get("worker_id") == root.get("id") and row.get("delivery") == root.get("delivery")), None)
    if record is None:
        if package_only:
            raise ValueError("本轮缺少宿主确认的出包与验包签收，保留上次验收版本")
        raise ValueError("本轮缺少宿主确认的隔离 Windows 安装和首启回执，保留上次验收版本")
    try:
        workspace = Path(record["installer_workspace"])
        expected = (record["installer_path"], record["installer_sha256"])
        if _verified_package(run, requirement, workspace, record["source_commit"], events) != expected:
            raise ValueError("本轮验包安装器与出包签收不一致" if package_only else
                             "本轮验包安装器与独立启动签收不一致")
        if _committed_candidate(workspace) != record["source_commit"]:
            raise ValueError("签收后整合提交已变化")
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, SubprocessError) as exc:
        raise ValueError(f"本轮缺少可复核的安装器绑定。{exc}。保留上次验收版本") from exc
    if package_only:
        return
    if record["installed_run_id"] == run.name:
        binding = registered(Path(requirement["profile"]), requirement["project_id"])
        problem = in_run_installed_evidence_problem(
            run, events, binding, record["source_commit"], record["installer_sha256"],
            record.get("reviewer_id"), record.get("reviewer_delivery"),
            reviewer_template=record.get("reviewer_template", "installed_verify"))
    else:
        problem = _evidence_problem(run.parent, requirement, record["installed_run_id"], record["source_commit"],
                                    record["installer_sha256"])
    if problem:
        raise ValueError(f"本轮隔离 Windows 安装和首启未签收。{problem}。保留上次验收版本")
