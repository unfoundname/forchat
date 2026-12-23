"""Bind a Workbench command's evidence to the authorized checkout and source."""
import json
from pathlib import Path
from subprocess import SubprocessError

from ...atomic_file import ordinary_project_file, read_regular_file
from ...check_evidence import candidate_fingerprints
from ...check_specs import relative_check_path
from ...command_result import (
    WORKBENCH_PACKAGE_BINDING,
    WORKBENCH_VERIFY_COMMAND,
    AcceptedPackageCommand,
    observed_generated_files,
)
from ...primitives.workspace import worker_root
from ...worktree import GitWorktreeFactory, tracked_changes
from ..command_scope import ScopedCommand
from ..dispatch_paths import registered_slice


def validate_registered_package_plan(run, plan):
    """Refuse a Workbench plan that cannot consume its registered package inputs."""
    marker = run / WORKBENCH_PACKAGE_BINDING
    if not marker.exists() and not marker.is_symlink():
        return
    if plan.get("acceptance_owner") != "owner:build":
        if any(case["name"] in {"portable", "package"} and "command" in case
               for case in plan.get("acceptance_cases", [])):
            raise ValueError("正式便携包和安装器阶段须交给原 owner:build，请在该实例用 send_worker 续派")
        return
    try:
        if marker.resolve() != marker.absolute():
            raise ValueError
        raw = read_regular_file(marker, 64 * 1024)
        spec = json.loads(raw or b"")["installed"]["workbench_package"]
        tree = Path(plan["slice_checkout"])
        package_path = (tree / spec["output"]).as_posix()
        archive_path = (tree / spec["portable_input"]).as_posix()
        cases = {case["name"]: case for case in plan["acceptance_cases"]}
        package, verify = cases["package"], cases["verify"]
    except (OSError, KeyError, TypeError, ValueError):
        raise ValueError("无法核对已登记的 Workbench 打包派单") from None
    if package["command"] != spec["command"] or package["outputs"] != [package_path]:
        raise ValueError(f"package 须沿用登记的安装命令和输出 {package_path}")
    if archive_path not in cases.get("portable", {}).get("outputs", []):
        raise ValueError(f"portable.outputs 须声明已登记的便携 ZIP {archive_path}")
    if archive_path not in package["inputs"] or "portable" not in package["after"]:
        raise ValueError(f"package.inputs 须引用已登记的便携 ZIP {archive_path}，after 须包含 portable")
    if package_path not in verify["inputs"]:
        raise ValueError(f"verify.inputs 须引用本轮安装器 {package_path}")


def clean_workbench_head(factory, checkout):
    return (factory or GitWorktreeFactory).revision(checkout) if tracked_changes(checkout) == [] else ""


def planned_commands(cases):
    return tuple(ScopedCommand(tuple(case["command"])) for case in cases)


def _build_checkout(runtime, worker, root):
    tree = (worker.dispatch_preflight or {}).get("slice_checkout")
    if worker.template == "workbench" and runtime.worktree_factory and relative_check_path(tree):
        return registered_slice(runtime.worktree_factory, root, tree)
    if (runtime.wf.name == "heavy" and worker.template == runtime.wf.entry == "root"
            and runtime.wf.workers[worker.template].dispatch_acceptance == "commands"
            and worker.parent_id is None and not worker.scope and not tree
            and root == runtime.workspace.root.resolve()):
        return root
    raise ValueError("找不到当前构建负责人的原始工作目录")


def opted_workbench_head(runtime, worker, root):
    run = getattr(runtime, "dir", None)
    binding = worker.dispatch_preflight or {}
    approved = binding.get("acceptance_commit")
    registered_owner = (binding.get("acceptance_owner") == "owner:build" and run is not None
                        and (run / WORKBENCH_PACKAGE_BINDING).is_file())
    if run is None or not (approved or registered_owner):
        return None
    try:
        checkout = _build_checkout(runtime, worker, root)
        current = clean_workbench_head(runtime.worktree_factory, checkout)
        return current if not approved or approved == current else ""
    except (AttributeError, KeyError, OSError, ValueError, RuntimeError, SubprocessError):
        return ""


def _replayed_portable_outputs(runtime, worker, checkout, receipt):
    """Older stage receipts omitted replacements even though the journal kept their full witness."""
    if not receipt.get("source_commit") or receipt.get("call_ts") is None or not receipt.get("ok"):
        return {}
    for event in runtime.log.iter_events():
        if (event.get("type") != "command_observations" or event.get("worker_id") != worker.id
                or event.get("delivery") != receipt.get("delivery") or event.get("call_ts") != receipt["call_ts"]):
            continue
        command = event.get("accepted_command", {})
        if (command.get("owner") != "owner:build" or command.get("case") != "portable"
                or command.get("source_commit") != receipt["source_commit"]
                or Path(command.get("checkout", "")) != checkout):
            return {}
        generated = observed_generated_files(event.get("observations", []))
        return {path: value for path, value in generated.items() if path in command.get("outputs", [])}
    return {}


def accepted_package_command(runtime, worker, args, pending) -> AcceptedPackageCommand | None:
    """Expose current packaging inputs only for the registered Heavy build owner."""
    if not pending or runtime.wf.name != "heavy":
        return None
    case, inputs, prior, before = pending
    binding = worker.dispatch_preflight or {}
    factory = runtime.worktree_factory
    relative_tree = binding.get("slice_checkout")
    cmd = tuple(case["command"])
    registered = (runtime.dir / WORKBENCH_PACKAGE_BINDING).is_file()
    verify = (case["name"] == "verify" and not before and not case.get("expected_exit", 0)
              and registered and cmd in {WORKBENCH_VERIFY_COMMAND, ("node", "scripts/verify-package.mjs")})
    if (case["name"] not in {"build", "portable", "package"} and not verify
            or binding.get("acceptance_owner") != "owner:build"
            or worker.scope != ([relative_tree] if relative_tree else [])
            or args["command"] != case["command"] or not (before or verify)):
        return None
    build = worker.acceptance_receipts["build"] if "build" in prior else {}
    portable = worker.acceptance_receipts["portable"] if "portable" in prior else {}
    compiled = build.get("outputs", {})
    portable_files = {path: digest for path, digest in portable.get("created", {}).items() if inputs.get(path) == digest}
    paths = set(inputs) | set(compiled) | set(before)
    direct_inputs_missing = (case["name"] == "package" and (relative_tree or registered)
                             and not set(compiled).intersection(inputs))
    if (direct_inputs_missing or len(paths) > 64 or len(before) > 16
            or any(len(path) > 1024 for path in paths) or len(case["command"]) > 32
            or any(len(arg) > 1024 for arg in case["command"])):
        return None
    try:
        root = worker_root(worker, runtime.workspace)
        checkout = _build_checkout(runtime, worker, root)
        if checkout.resolve(strict=True) != checkout or (root / args.get("cwd", "")).resolve() != checkout:
            return None
        local = {path: (root / path).relative_to(checkout).as_posix() for path in paths}
        sources = {local[path]: digest for path, digest in {**inputs, **compiled}.items()}
        if any(ordinary_project_file(checkout, Path(path)) is None for path in sources):
            return None
        outputs = tuple(local[path] for path in before)
        if any((checkout / path).resolve() != checkout / path for path in outputs):
            return None
        commit = clean_workbench_head(factory, checkout)
        if (not commit or commit != binding.get("acceptance_commit", commit)
                or candidate_fingerprints(checkout, list(sources)) != sources):
            return None
        if case["name"] == "package" and portable.get("source_commit") == commit:
            missing = {path: digest for path, digest in portable.get("outputs", {}).items()
                       if path in local and inputs.get(path) == digest and path not in portable_files}
            if missing:
                observed = _replayed_portable_outputs(runtime, worker, checkout, portable)
                portable_files.update((path, digest) for path, digest in missing.items()
                                      if observed.get(local[path]) == digest)
    except (OSError, ValueError, RuntimeError, SubprocessError):
        return None
    package_call = None
    if verify and "package" in prior:
        package = worker.acceptance_receipts["package"]
        if package.get("source_commit") == commit and package.get("call_ts") is not None:
            package_call = (worker.id, package["delivery"], package["call_ts"])
    return AcceptedPackageCommand("owner:build", checkout, commit, cmd,
                                  tuple(sorted((local[path], digest) for path, digest in inputs.items())),
                                  outputs, tuple(sorted((local[path], digest) for path, digest in compiled.items())),
                                  prior.get("build", ""), case["name"], build.get("source_commit"),
                                  portable.get("source_commit"),
                                  tuple(sorted((local[path], digest) for path, digest in portable_files.items())),
                                  package_call=package_call)
