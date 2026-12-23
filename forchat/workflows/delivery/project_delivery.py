"""Identify project operations that can supply a formal receipt."""

import re
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from functools import cache
from pathlib import Path
from subprocess import SubprocessError

from ...atomic_file import ordinary_project_file, read_regular_file
from ...command_result import delivery_succeeded, project_argv, valid_argv
from ...node_check_entries import LOCKED_INSTALLS, NPM_INSTALL, locked_install, package_manifest
from ...process_environment import has_launch_environment, process_environment
from ...workspace_scan import protected_path_problem
from ...worktree import git_at, tracked_files_at
from ..candidate_verification import verification_run
from ..command_scope import ScopedCommand, parse_command_scope
from ..workflow_gates import manages_project_commands
from .entry_command_plan import project_install
from .node_build_inputs import record_stage
from .package_commands import package_invocation

_INIT = {("npm", "init", "-y"), ("npm", "init", "--yes"), ("pnpm", "init")}
_SEED_INSTALL = {("npm", "install"), ("pnpm", "install"), ("pnpm", "add")}
_SEED_FILES = {"package.json", *LOCKED_INSTALLS.values()}
_DEPENDENCY = re.compile(r"(?:@[a-z0-9_.-]+/)?[a-z0-9][a-z0-9_.-]*(?:@[\w.*~^+-]+)?", re.ASCII)


def validate_outputs(entry):
    if entry.reuse_outputs:
        raise ValueError("交付入口只声明实际输出文件或目录，复用由宿主核对回执")
    for name in entry.outputs:
        parts = {part.casefold() for part in Path(name).parts}
        if protected_path_problem(Path(name)) or parts & {".worktrees", "forchat-input", ".forchat-backups", ".screenshots"}:
            raise ValueError("生成物不能写入受保护目录")


def project_scripts(root, cwd="."):
    """Resolve npm aliases at most once per tool request within this checkout."""
    @cache
    def load():
        if not isinstance(cwd, str):
            return {}
        try:
            work = (root / cwd).resolve()
            if work.is_relative_to(root) and ".worktrees" not in work.relative_to(root).parts:
                scripts = package_manifest(work).get("scripts")
                if isinstance(scripts, dict):
                    return scripts
        except (OSError, ValueError, RuntimeError):
            pass
        return {}
    return load


def _git(root, *args):
    proc = git_at(root, *args, timeout=30)
    if proc.returncode:
        raise ValueError((proc.stderr or proc.stdout or "无法读取项目仓库")[-500:])
    return proc.stdout


def _seed_start(runtime, worker, argv):
    root = runtime.workspace.root
    if (worker.id in runtime._dispatched_parents or (worker.dispatch_preflight or {}).get("integration_base")
            or any(w.parent_id == worker.id for w in runtime.workers.values())):
        raise ValueError("已派工，保留各分支共同的初始化版本。请用锁定安装。")
    head = runtime.worktree_factory.revision(root)
    if _git(root, "status", "--porcelain", "-z"):
        raise ValueError("项目有未提交内容，不能在初始化中改动。")
    files = tracked_files_at(root, head)
    if argv in _INIT:
        if files or any((root / name).exists() for name in _SEED_FILES):
            raise ValueError("仅空项目可初始化包清单。已有项目直接使用锁定安装。")
    else:
        if not files <= _SEED_FILES or not any(
                row.get("delivery_command", {}).get("seed_commit") == head and row.get("passed")
                for row in runtime.log.query(type="tool_result", worker_id=worker.id)):
            raise ValueError("只能为主控刚初始化的清单选择依赖。已有项目请用锁定安装。")
        for part in argv[2:]:
            if part not in {"-D", "--save-dev", "--offline", "--no-audit", "--no-fund"} and not _DEPENDENCY.fullmatch(part):
                raise ValueError("首派前只接受包名及版本，不能运行任意项目生成器或本地脚本。")
        package_manifest(root)
    return head


@contextmanager
def seed_context(root, argv):
    """Use the installed package manager and allow Unicode project directories."""
    if argv == ["pnpm", "init"] and not has_launch_environment():
        with process_environment(lambda *_: nullcontext({"PNPM_CONFIG_INIT_PACKAGE_MANAGER": "false"})):
            yield
        return
    if argv[:2] != ["npm", "init"] or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,213}", root.name):
        yield
        return
    # npm otherwise derives a registry name from the directory, rejecting e.g.
    # Chinese project names. Seed only the name and private flag in the empty repo.
    path = root / "package.json"
    initial = b'{"name":"app","private":true}\n'
    with path.open("xb") as handle:
        handle.write(initial)
        identity = path.stat()
    try:
        yield
    finally:
        if (ordinary_project_file(root, Path(path.name)) and path.stat().st_ino == identity.st_ino
                and read_regular_file(path, len(initial)) == initial):
            path.unlink()


def finish_seed(runtime, plan, receipt, result):
    """Record only manifests generated on our own empty branch, before its first fork."""
    if not delivery_succeeded(receipt):
        return result, receipt
    root = runtime.workspace.root
    try:
        if runtime.worktree_factory.revision(root) != plan.commit:
            raise ValueError("初始化期间项目提交已变化")
        package_manifest(root)
        changes = _git(root, "status", "--porcelain", "-z", "--no-renames").split("\0")
        names = [row[3:] for row in changes if row]
        if not set(names) <= _SEED_FILES or any(not ordinary_project_file(root, Path(n)) for n in names):
            raise ValueError("出现清单或锁文件以外的改动，已保留现场")
        if names:
            _git(root, "add", "--", *names)
            _git(root, "commit", "--only", "--quiet", "-m", "Initialize project dependencies", "--", *names)
        receipt["seed_commit"] = runtime.worktree_factory.revision(root)
        result += ("\n已准备项目清单与依赖基准，首次派工将从此版本分支：" + receipt["seed_commit"]
                   + "。能按契约开工的需求可直接 dispatch，无需额外查询 Git 或逐项试运行。")
    except (OSError, RuntimeError, ValueError, SubprocessError) as exc:
        receipt["validation_error"] = str(exc)
        result += f"\n错误：无法确认初始化版本，{exc}"
    return result, receipt


def _standard_entry(argv):
    if len(argv) == 3 and argv[0] in {"npm", "pnpm"} and argv[1] == "run":
        name = argv[2]
    elif len(argv) == 2 and argv[0] in {"python", "node"}:
        name = Path(argv[1]).stem
    else:
        return False
    return bool(re.fullmatch(r"(?:build|release|package|pack|dist|make|verify|inspect)(?:[:._-][\w.-]+)*", name))


_OPERATION = re.compile(
    r"(?:项目初始化|初始化(?:项目|仓库)?|(?:安装|装)(?:项目)?依赖|(?:项目|整合)?构建|"
    r"(?:重新|试)?打包|出包|验包|(?:整理|生成|写|编写|提交|签发)?最终(?:交付|发布)?报告)"
)


def routine_only(text):
    """Match an explicit list of operations, never infer intent from a keyword in a brief."""
    body = re.sub(r"^(?:请|帮忙|只需|只|仅|负责|直接|执行|运行|\s)+", "", text).strip("。 .")
    body = re.sub(r"[，, ]+(?:并)?(?:交回|返回|提供)(?:真实)?(?:退出码|结果|日志)$", "", body)
    parts = re.split(r"[、，,；;和及与]|&&", body)
    for part in parts:
        item = part.strip(" \x60")
        if _OPERATION.fullmatch(item):
            continue
        try:
            argv = tuple(project_argv(item))
        except ValueError:
            return False
        if not (argv in _INIT or locked_install(argv) or argv in _SEED_INSTALL or _standard_entry(argv)):
            return False
    return True


def project_step(runtime, worker, args, plan, *, background, local=False):
    """Bind one operation. A corrected local output list needs a fresh successful receipt."""
    if (not manages_project_commands(runtime.wf) or verification_run(worker)
            or not valid_argv(args.get("command")) or set(args) - {"command", "observe_outputs", "timeout_seconds"}
            or not runtime.worktree_factory or not runtime.workspace or worker.id != runtime._root_id):
        return plan
    argv = tuple(args["command"])
    if not local and argv in {("npm", "install"), ("pnpm", "install")}:
        install = project_install(runtime.workspace.root)
        if install and argv[0] == install[0]:
            argv = next((c.argv for c in plan.commands if locked_install(c.argv) and c.argv[0] == argv[0]), install)
            args["command"] = list(argv)
    existing = next((c for c in plan.commands if c.argv == argv), None)
    packing = package_invocation(argv, scripts=project_scripts(runtime.workspace.root))
    if packing and plan.work_pending:
        raise ValueError("还有实现未合入。可先构建和预检，收齐需求后由主控统一打包。")
    if existing:
        if args.get("observe_outputs") == list(existing.outputs):
            args.pop("observe_outputs")
        elif local and "observe_outputs" in args and not existing.preview and not existing.reuse_outputs:
            declaration = {"command": list(argv), "outputs": args["observe_outputs"]}
            if existing.inputs:
                declaration["inputs"] = list(existing.inputs)
            corrected, = parse_command_scope([declaration], delivery=True)
            validate_outputs(corrected)
            others = [item for item in plan.commands if item is not existing]
            if any(set(corrected.outputs).intersection(item.outputs) for item in others):
                raise ValueError("新清单和其他交付入口使用了相同文件，请明确唯一的生成入口。")
            args.pop("observe_outputs")
            return replace(plan, commands=(*others, corrected), project_entry=True,
                           reusable={key: v for key,v in plan.reusable.items() if key != argv})
        return plan
    if locked_install(argv):
        if argv == NPM_INSTALL[:2] and any(c.argv == NPM_INSTALL for c in plan.commands):
            return plan
        if "observe_outputs" in args:
            return plan
        head = plan.commit or runtime.worktree_factory.revision(runtime.workspace.root)
        return replace(plan, commit=head, commands=(*plan.commands, ScopedCommand(argv)))
    if argv in _INIT or argv[:2] in _SEED_INSTALL:
        if "observe_outputs" in args or background:
            raise ValueError("初始化会产生首派基准，请前台运行且省略 observe_outputs。")
        head = _seed_start(runtime, worker, argv)
        return replace(plan, commit=head, commands=(ScopedCommand(argv),), seed=True)
    if not plan.commit or not _standard_entry(argv):
        return plan
    if argv[0] == "node" and any(
            record_stage(runtime.workspace.root, plan.commit, cmd) == argv for cmd in plan.records_pending):
        raise ValueError("这一步已绑定原发布命令。请执行原数组，由宿主核对包并更新记录。")
    if packing and not args.get("observe_outputs"):
        raise ValueError("首次运行项目打包入口请给 observe_outputs 列出安装包、压缩包和发布记录等实际输出。")
    config = {"command": list(argv), "outputs": args["observe_outputs"]} if "observe_outputs" in args else list(argv)
    entry, = parse_command_scope([config], delivery=True)
    validate_outputs(entry)
    if any(set(entry.outputs).intersection(other.outputs) for other in plan.commands):
        raise ValueError("生成物已有对应命令，执行原入口以沿用回执。")
    args.pop("observe_outputs", None)
    return replace(plan, commands=(*plan.commands, entry), project_entry=bool(entry.outputs))
