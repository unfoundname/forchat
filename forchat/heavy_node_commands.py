"""Bind Heavy's pnpm installation and local Node tools to the managed environment."""
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from subprocess import SubprocessError
from tarfile import TarError
from uuid import uuid4

from .atomic_file import ordinary_project_file, read_regular_file, write_atomic_text
from .check_specs import relative_check_path
from .command_result import (
    EnvironmentPrerequisite,
    normalize_run_command,
    record_environment_blocker,
)
from .heavy_dependency_cache import frozen_dependency_entry
from .isolation import ProjectIsolation, current, exec_env, workspace_scope
from .node_check_environment import prepare_windows_pnpm
from .primitives.store import execution_lock
from .tools._command_witness import CommandWitness
from .tools.run_command import _allowlist
from .workspace_pnpm import (
    WORKSPACE_CONFIG,
    WorkspaceDependencies,
    copy_dependency_tree,
    workspace_project_root,
)

_LOCAL_NODE_TOOLS = {
    "node_modules/typescript/bin/tsc",
    "node_modules/vite/bin/vite.js",
    "node_modules/vitest/vitest.mjs",
}
_NODE_LINK_FLAGS = {"--preserve-symlinks", "--preserve-symlinks-main"}
_DIRECT_NODE = re.compile(
    r"""^[ \t]*(node(?:\.exe)?)[ \t]+(?:--preserve-symlinks(?:-main)?[ \t]+)*"""
    r"""("[^"\r\n]+"|'[^'\r\n]+'|[^\s"'|;&<>]+)(?=\s|$|[|>])""",
    re.IGNORECASE,
)


def _local_node_entry(command, shell):
    try:
        command, shell = normalize_run_command(command, shell)
    except ValueError:
        return None
    if isinstance(command, str) and shell is not False:
        match = _DIRECT_NODE.match(command)
        if match is None:
            return None
        executable, script = match.groups()
        executable = executable.lower().removesuffix(".exe")
        script = script.strip("'\"")
    elif isinstance(command, list) and shell is not True and len(command) > 1:
        executable = command[0].lower()
        script = next((arg for arg in command[1:] if arg not in _NODE_LINK_FLAGS), "")
    else:
        return None
    if executable not in {"node", "node.exe"} or executable not in _allowlist():
        return None
    entry = script.replace("\\", "/").removeprefix("./").lower()
    return entry if entry in _LOCAL_NODE_TOOLS else None


@contextmanager
def _install_lock(entry, deadline):
    while True:
        lock = execution_lock(entry)
        try:
            lock.__enter__()
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise TimeoutError("另一个负责人仍在准备该依赖集合")
            time.sleep(0.1)
        else:
            break
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def install_arguments(command):
    if isinstance(command, str):
        if command.strip() not in ("pnpm install", "pnpm i"):
            return None
        command = command.split()
    if not isinstance(command, list) or not command or not all(isinstance(s, str) for s in command):
        return None
    rest = list(command[1:])
    exe = Path(command[0]).name.lower()
    if exe in ("node", "node.exe"):
        while rest and re.fullmatch(r"--max-(old-space|semi-space)-size=\d+", rest[0]):
            rest.pop(0)
        if not rest or Path(rest.pop(0)).name.lower() not in {"pnpm.cjs","pnpm.mjs"}:
            return None
    elif exe not in {"pnpm", "pnpm.cmd", "pnpm.exe"}:
        return None
    while rest and rest[0] in {"-s", "--silent", "--config.verify-deps-before-run=false"}:
        rest.pop(0)
    if not rest or rest.pop(0) not in {"install","i"}:
        return None
    flags = set(rest)
    while rest:
        opt = rest.pop(0)
        if opt in {"--ignore-scripts","--prefer-offline","--offline","--frozen-lockfile"}:
            continue
        if opt == "--store-dir" and rest and rest.pop(0) == ".pnpm-store":
            continue
        if not re.fullmatch(r"--(?:(?:child|network)-concurrency=\d+|reporter=append-only|node-linker=hoisted|package-import-method=copy)",opt):
            return None
    return flags


def _inputs(tree):
    def read(name, limit):
        data = read_regular_file(tree / name, limit)
        if data is None:
            raise ValueError(f"无法读取安全的依赖输入 {name}")
        return data
    return read("package.json", 2**20), read("pnpm-lock.yaml", 32*2**20) if (tree/"pnpm-lock.yaml").exists() else b""


def fingerprint(manifest, lock):
    return hashlib.sha256(b"heavy-node-env-v2\0" + manifest + b"\0" + lock).hexdigest()


def _publish_ready(entry, source, *, regular_only=False):
    with tempfile.TemporaryDirectory(dir=entry) as publish_dir:
        publish = Path(publish_dir) / "ready"
        copy_dependency_tree(source, publish, regular_only=regular_only)
        publish.rename(entry / "ready")


def _linked_ready(cache, entry, inputs):
    try:
        pointer = read_regular_file(entry / "source-key", 64)
    except FileNotFoundError:
        return None
    if not pointer or not re.fullmatch(rb"[0-9a-f]{64}", pointer):
        return None
    linked = cache / pointer.decode("ascii") / "ready"
    if linked.is_dir() and linked.resolve() == linked and _inputs(linked) == inputs:
        return linked
    return None


def _require_ready_inputs(ready, inputs):
    if (ready.resolve() != ready or _inputs(ready) != inputs
            or ordinary_project_file(ready, Path("node_modules/.forchat-runtime/node.exe")) is None):
        raise ValueError("冻结依赖缓存与锁文件不符或缺少受管 Node")


def reuse_workbench_dependency_cache(tree, cache, *, frozen_cache, toolchain, deadline):
    """Populate the pinned adapter's local ready path from already prepared dependencies."""
    inputs = _inputs(tree)
    if not inputs[1]:
        raise ValueError("Workbench 打包需要已准备好的冻结锁文件")
    entry = cache / fingerprint(*inputs)
    if entry.resolve() != entry:
        raise ValueError("Workbench 依赖缓存经过文件链接")
    entry.mkdir(parents=True, exist_ok=True)
    ready = entry / "ready"
    with _install_lock(entry, deadline):
        if not ready.exists():
            source = _linked_ready(cache, entry, inputs)
            if source is None:
                shared = frozen_dependency_entry(frozen_cache, tree, inputs,
                                                 frozen_archive=False, toolchain=toolchain)
                if shared is None or not (shared / "ready").is_dir():
                    raise ValueError("当前候选的冻结依赖未就绪，请先由原环境负责人准备")
                source = shared / "ready"
            _require_ready_inputs(source, inputs)
            _publish_ready(entry, source, regular_only=True)
        _require_ready_inputs(ready, inputs)
        if _inputs(tree) != inputs:
            raise ValueError("Workbench 打包依赖输入在复用期间变更")


def _prepare_ready(entry, manifest, lock, *, toolchain, offline, deadline, shared):
    ready = entry / "ready"
    if shared and ready.resolve() != ready:
        raise ValueError("冻结依赖缓存经过文件链接")
    warm = ready.is_dir()
    if not warm:
        with tempfile.TemporaryDirectory(prefix="fcdep-") as tmp:
            stage = Path(tmp)
            candidate = stage / "candidate"
            candidate.mkdir()
            (candidate / "package.json").write_bytes(manifest)
            if lock:
                (candidate / "pnpm-lock.yaml").write_bytes(lock)
            failure = entry / ("offline-error" if offline else "install-error")
            if failure.is_file() and time.time() - failure.stat().st_mtime < 60:
                raise RuntimeError("近期同一输入已失败，请沿用原负责人查看诊断：" + failure.read_text("utf8"))
            try:
                with workspace_scope(stage):
                    prepare_windows_pnpm(candidate, stage / "install", create_lock=not lock, offline=offline,
                                         toolchain=toolchain, deadline=deadline)
            except EnvironmentPrerequisite as exc:
                # The prerequisite is checked against the current environment
                # on every attempt; never replay a stale untyped cache error.
                exc.inputs_sha256 = fingerprint(manifest, lock)
                raise
            except (OSError, RuntimeError, ValueError) as exc:
                write_atomic_text(failure, str(exc))
                raise
            if shared and _inputs(candidate) != (manifest, lock):
                raise ValueError("受管安装改写了冻结依赖输入")
            _publish_ready(entry, candidate, regular_only=shared)
    return ready, warm


def _managed_workspace_install(tree, cache, flags, *, toolchain, timeout, refresh_receipt):
    entry = cache / hashlib.sha256(os.fsencode(tree)).hexdigest()
    entry.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with _install_lock(entry, deadline):
        workspace = WorkspaceDependencies.read(tree)
        if not workspace.lock and "--frozen-lockfile" in flags:
            raise EnvironmentPrerequisite("pnpm", "managed_dependencies_missing", "缺少冻结的 pnpm-lock.yaml，无法准备依赖")
        receipt = tree / "node_modules/.forchat-runtime/inputs.sha256"
        if receipt.resolve() != receipt:
            raise ValueError("依赖路径经过链接，请核对工作树")
        key = workspace.fingerprint(workspace.lock)
        if receipt.is_file() and receipt.read_text("ascii") == key and receipt.with_name("node.exe").is_file():
            if refresh_receipt:
                write_atomic_text(receipt, key)
            return "已复用本工作树的 workspace 依赖环境"
        if (tree / "node_modules").exists():
            raise ValueError("已有未匹配的 node_modules，保留原目录；请使用干净候选或由原负责人核对")
        offline = "--offline" in flags or getattr(current(), "network", "egress") != "egress"
        with tempfile.TemporaryDirectory(prefix="fcdep-") as temp:
            stage = Path(temp)
            with workspace_scope(stage):
                prepare_windows_pnpm(tree, stage / "install", create_lock=not workspace.lock, offline=offline,
                                     toolchain=toolchain, deadline=deadline, workspace=workspace)
    return "当前工作树的 pnpm workspace 依赖已就绪，安装脚本未执行"


def managed_install(tree, cache, flags, *, toolchain=None, timeout=600, frozen_cache=None, frozen_archive=False,
                    refresh_receipt=False):
    manifest_file = tree / "package.json"
    if not manifest_file.exists() and not manifest_file.is_symlink():
        raise EnvironmentPrerequisite("pnpm", "managed_dependencies_missing", "缺少 package.json，无法准备依赖")
    config = tree / WORKSPACE_CONFIG
    if config.exists() or config.is_symlink():
        return _managed_workspace_install(tree, cache, flags, toolchain=toolchain, timeout=timeout,
                                          refresh_receipt=refresh_receipt)
    manifest, lock = _inputs(tree)
    key = fingerprint(manifest, lock)
    if set(json.loads(manifest).get("pnpm", {})) & {"overrides","patchedDependencies","packageExtensions"}:
        raise EnvironmentPrerequisite("pnpm", "managed_dependencies_invalid",
                                      "清单包含自定义依赖解析，不能按标准单包方案签收", inputs_sha256=key)
    if not lock and "--frozen-lockfile" in flags:
        raise EnvironmentPrerequisite("pnpm", "managed_dependencies_missing", "缺少冻结的 pnpm-lock.yaml",
                                      inputs_sha256=key)
    entry = cache / key
    entry.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with _install_lock(entry, deadline):
        receipt = tree / "node_modules/.forchat-runtime/inputs.sha256"
        if receipt.resolve() != receipt:
            raise ValueError("依赖路径经过链接，请核对工作树")
        if receipt.is_file() and receipt.read_text("ascii")==key and receipt.with_name("node.exe").is_file():
            if refresh_receipt:
                # An explicit install can reissue the verified stamp without
                # repopulating the worktree or weakening output freshness checks.
                write_atomic_text(receipt, key)
            return "已复用本工作树的依赖环境"
        if (tree / "node_modules").exists():
            raise ValueError("已有未匹配的 node_modules，保留原目录；请使用干净候选或由原负责人核对")
        ready = entry / "ready"
        linked = _linked_ready(cache, entry, (manifest, lock))
        shared_entry = None
        if linked is not None:
            ready = linked
        if not ready.is_dir():
            shared_entry = frozen_dependency_entry(frozen_cache, tree, (manifest, lock),
                                                   frozen_archive=frozen_archive, toolchain=toolchain)
        if shared_entry is not None:
            shared_entry.mkdir(parents=True, exist_ok=True)
        offline = "--offline" in flags or getattr(current(), "network", "egress") != "egress"
        with _install_lock(shared_entry, deadline) if shared_entry is not None else nullcontext():
            warm = False
            if not ready.is_dir():
                ready, warm = _prepare_ready(shared_entry or entry, manifest, lock, toolchain=toolchain,
                                             offline=offline, deadline=deadline, shared=shared_entry is not None)
            if shared_entry is not None:
                _require_ready_inputs(ready, (manifest, lock))
        resolved_lock=(ready/"pnpm-lock.yaml").read_bytes()
        if not lock:
            locked_entry = cache / fingerprint(manifest, resolved_lock)
            locked_entry.mkdir(exist_ok=True)
            write_atomic_text(locked_entry / "source-key", key)
        # Inherit the candidate ACL. Windows 0700 temp dirs hide their contents
        # from the worker AppContainer even after node_modules is renamed.
        staged = tree / (".forchat-deps-" + uuid4().hex)
        try:
            copy_dependency_tree(ready/"node_modules", staged, regular_only=shared_entry is not None)
            (staged/".forchat-runtime/inputs.sha256").write_text(fingerprint(manifest,resolved_lock),"ascii")
            if _inputs(tree)!=(manifest,lock):
                raise ValueError("依赖输入已变更，重新核对当前候选")
            if not lock:
                with (tree/"pnpm-lock.yaml").open("xb") as target:
                    target.write(resolved_lock)
            staged.rename(tree/"node_modules")
        finally:
            if staged.exists() and staged.resolve() == staged:
                shutil.rmtree(staged)
    if shared_entry is not None and warm:
        return "已复用跨运行冻结依赖，并复制到当前工作树"
    return "Node 22、pnpm 9 锁定依赖已就绪；安装脚本未执行，原生组件及打包须单独验收"


def _dependency_diagnostic(exception, tree):
    message = str(exception)
    if isinstance(exception, EnvironmentPrerequisite):
        message += record_environment_blocker(exception.tool, tree, exception.reason, message,
                                              inputs_sha256=exception.inputs_sha256)
    return message


def bind_heavy_commands(external, root, run_dir, *, toolchain=None, frozen_cache=None):
    from .nested_pnpm import nested_pnpm
    from .process_environment import process_environment
    from .workbench_packaging import run_workbench_package

    cache = run_dir / "node-environments"

    def install(tree, flags, timeout, *, refresh_receipt=False):
        return managed_install(workspace_project_root(tree, root), cache, flags, toolchain=toolchain,
                               timeout=timeout, frozen_cache=frozen_cache,
                               refresh_receipt=refresh_receipt)

    def wrap_nested(invoke, *, checking=False, node_directory=None):
        @contextmanager
        def environment(cwd, timeout):
            with nested_pnpm(cwd, timeout, root, install, checking) as values:
                if node_directory is not None:
                    path = values.get("PATH", os.environ.get("PATH", ""))
                    # Node's ESM loader captures realpath before the preload
                    # adapters. The hoisted environment has no symlinks, and
                    # retaining this path avoids walking private drive roots.
                    options = exec_env(current(), os.environ)["NODE_OPTIONS"]
                    values = {**values, "PATH": str(node_directory) + os.pathsep + path,
                              "NODE_OPTIONS": options + " --preserve-symlinks"}
                yield values

        def wrapped(raw):
            with process_environment(environment):
                return invoke(raw)
        return wrapped

    registered = external.get("bash")

    def invoke(raw):
        original = registered[1]
        args = json.loads(raw)
        if result := run_workbench_package(run_dir, args, frozen_cache=frozen_cache, toolchain=toolchain):
            return result
        command = args.get("command")
        entry = _local_node_entry(command, args.get("shell"))
        flags = install_arguments(command)
        if entry is None and (flags is None or (args.get("shell") is True and not isinstance(command, str))):
            return wrap_nested(original)(raw)
        tree = (root / (args.get("cwd") or ".")).resolve()
        if not tree.is_relative_to(root) or not tree.is_dir():
            return "错误：依赖目标不在工作区"
        if current() and (current().filesystem not in {"workspace","temp"} or current().process == "none"):
            return "错误：当前执行策略不允许准备项目依赖"
        if entry is not None:
            if not isinstance(current(), ProjectIsolation):
                return "错误：本地 Node 工具须在 Heavy 项目的隔离工作树中准备依赖"
            try:
                timeout = max(1, min(600, float(args.get("timeout_seconds", 120))))
                deadline = time.monotonic() + timeout
                install(tree, {"--frozen-lockfile"}, timeout)
                script = tree / entry
                if script.resolve() != script or not script.is_file():
                    raise ValueError(f"冻结依赖中缺少可执行入口 {entry}")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("命令时限已在依赖准备阶段耗尽")
            except (OSError, ValueError, TypeError, RuntimeError, SubprocessError, TarError) as exc:
                return "错误：无法准备受管 Node 工具：" + _dependency_diagnostic(exc, tree)
            args["timeout_seconds"] = max(1, remaining)
            launcher = workspace_project_root(tree, root) / "node_modules/.forchat-runtime"
            return wrap_nested(original, node_directory=launcher)(json.dumps(args, ensure_ascii=False))
        try:
            timeout = max(1, min(600, float(args.get("timeout_seconds", 120))))
            witness = CommandWitness(tree, args.get("observe_outputs"), False)
        except (OSError,ValueError,TypeError) as exc:
            return f"错误：依赖命令参数无效：{exc}"
        try:
            result=install(tree, flags, timeout, refresh_receipt=True)
            code=0
        except (OSError, ValueError, RuntimeError, SubprocessError, TarError) as exc:
            result = _dependency_diagnostic(exc, tree)
            code = 1
        argv=args["command"]
        display=argv if isinstance(argv,str) else " ".join(argv)
        return f"$ {display}\ncwd={tree}\nexit={code}\nstdout:\n{result}" + witness.finish(exit_code=code, stdout=result)
    result = dict(external)
    if registered:
        result["bash"] = registered[0], invoke
    if "run_checks" in result:
        check_spec, check = result["run_checks"]
        nested_check = wrap_nested(check, checking=True)

        def check_with_dependencies(raw):
            policy = current()
            if (os.name != "nt" or not isinstance(policy, ProjectIsolation)
                    or policy.process == "none" or policy.filesystem not in {"workspace", "temp"}):
                return nested_check(raw)
            try:
                args = json.loads(raw)
            except (TypeError, ValueError):
                return nested_check(raw)
            if not isinstance(args, dict) or not isinstance(args.get("checks"), list) or not args["checks"]:
                return nested_check(raw)
            references = args.get("baseline_files")
            paths = {Path(item) for item in references if relative_check_path(item)} if isinstance(references, list) else set()
            packages = sorted({path.parent for path in paths
                               if path.name == "pnpm-lock.yaml" and path.with_name("package.json") in paths})
            for package in packages:
                try:
                    tree = root / package
                    if tree.resolve() != tree:
                        raise ValueError("冻结依赖目录经过链接")
                    modules = tree / "node_modules"
                    if modules.is_dir() and not (modules / ".forchat-runtime/inputs.sha256").is_file():
                        continue
                    timeout = max(1, min(600, float(args.get("timeout_seconds", 600))))
                    install(tree, {"--frozen-lockfile"}, timeout)
                except (OSError, ValueError, TypeError, RuntimeError, SubprocessError, TarError) as exc:
                    return f"错误：验收的受管依赖未就绪（{package.as_posix()}）：" + _dependency_diagnostic(exc, tree)
            return nested_check(raw)

        result["run_checks"] = check_spec, check_with_dependencies
    return result
