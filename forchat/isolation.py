"""Apply IsolationPolicy to a worker's execution scope.

The policy is carried in a ContextVar so tools do not need a new parameter on
every call. A worker thread sets the scope once; subprocess helpers read it.
"""
from __future__ import annotations

import base64
import os
import zlib
from contextlib import contextmanager
from contextvars import ContextVar, Token
from functools import lru_cache
from pathlib import Path
from typing import Iterator
from urllib.parse import quote

from .primitives.environment import IsolationPolicy, LocalDevelopment, ProjectIsolation

_CURRENT: ContextVar[IsolationPolicy | None] = ContextVar("forchat_isolation", default=None)
_WORKSPACE: ContextVar[Path | None] = ContextVar("forchat_workspace", default=None)
_ALLOW_HOST_PATHS: ContextVar[bool] = ContextVar("forchat_allow_host_paths", default=False)
_MEMORY: ContextVar[int | None] = ContextVar("forchat_memory_limit", default=None)
_RUN_JOB: ContextVar[object | None] = ContextVar("forchat_run_job", default=None)
_VISUAL_DIRECTORY: ContextVar[str | None] = ContextVar("forchat_visual_directory", default=None)
_LOCAL_WRITE: ContextVar[bool] = ContextVar("forchat_project_write", default=False)


@contextmanager
def command_scope(operation):
    """Scope the native write boundary to Worker commands, including their descendants."""
    token = _LOCAL_WRITE.set(_LOCAL_WRITE.get() or operation in ("bash", "run_checks"))
    try:
        yield
    finally:
        _LOCAL_WRITE.reset(token)


def current() -> IsolationPolicy | None:
    return _CURRENT.get()


def memory_limit() -> int | None:
    return _MEMORY.get()


def run_job() -> object | None:
    return _RUN_JOB.get()


@contextmanager
def job_scope(job: object | None) -> Iterator[None]:
    token = _RUN_JOB.set(job)
    try:
        yield
    finally:
        _RUN_JOB.reset(token)


@contextmanager
def memory_scope(limit_mb: int | None) -> Iterator[None]:
    token = _MEMORY.set(limit_mb)
    try:
        yield
    finally:
        _MEMORY.reset(token)


def workspace() -> Path:
    return _WORKSPACE.get() or Path.cwd()


def bound_workspace() -> Path | None:
    return _WORKSPACE.get()


@contextmanager
def visual_worktree_scope(directory: str | None) -> Iterator[None]:
    token = _VISUAL_DIRECTORY.set(directory)
    try:
        yield
    finally:
        _VISUAL_DIRECTORY.reset(token)


def visual_worktree() -> Path | None:
    """Keep visual artifacts in an assigned slice of a shared workspace."""
    root = bound_workspace()
    directory = _VISUAL_DIRECTORY.get()
    if root is None or not directory:
        return root
    root = root.resolve()
    location = root / directory
    if (not location.is_relative_to(root) or location.resolve() != location or not location.is_dir()):
        raise ValueError("截图所在的 Worker 工作树无效")
    return location


def host_paths_allowed() -> bool:
    return _ALLOW_HOST_PATHS.get()


def resolve_path(path: str | Path = ".") -> Path:
    """Resolve tool paths against the thread-bound worker workspace."""
    raw = Path(path)
    if host_paths_allowed():
        raw = raw.expanduser()
    return (raw if raw.is_absolute() else workspace() / raw).resolve()


def resolve_cwd(cwd: str = "") -> tuple[Path | None, str | None]:
    """Resolve a worker cwd under the current filesystem scope."""
    root = workspace().resolve()
    work = resolve_path(cwd) if cwd else root
    if host_paths_allowed():
        return work, None
    try:
        work.relative_to(root)
    except ValueError:
        return None, f"错误：cwd 越界：{work}"
    return work, None


@contextmanager
def workspace_scope(path: Path | str, *, allow_host_paths: bool = False) -> Iterator[None]:
    token = _WORKSPACE.set(Path(path))
    host_token = _ALLOW_HOST_PATHS.set(allow_host_paths)
    try:
        yield
    finally:
        _ALLOW_HOST_PATHS.reset(host_token)
        _WORKSPACE.reset(token)


@contextmanager
def isolation_scope(policy: IsolationPolicy | None) -> Iterator[None]:
    token: Token = _CURRENT.set(policy)
    try:
        yield
    finally:
        _CURRENT.reset(token)


@lru_cache(maxsize=1)
def _node_project_preload() -> str:
    # AppContainer cannot read a --require path under the desktop installation.
    # Ship the same media helper in the existing in-memory preload.
    driver = Path(__file__).with_name("project_node_stdio.mjs").read_text("utf8")
    media = Path(__file__).with_name("test_media.cjs").read_text("utf8")
    combined = driver + "\nif (process.env.FORCHAT_TEST_MEDIA === 'synthetic') {\nconst require = createRequire(process.execPath);\n" + media + "\n}"
    source = "\n".join(line for line in combined.splitlines() if not line.lstrip().startswith("// ")).encode()
    # Keep NODE_OPTIONS below cmd.exe's per-variable limit, including for npm.cmd.
    payload = base64.urlsafe_b64encode(zlib.compress(source, 9)).decode("ascii")
    bootstrap = ("await import('data:text/javascript;base64,'+(await import('node:zlib'))"
                 f".inflateSync(Buffer.from('{payload}','base64url')).toString('base64'))")
    return "--import=data:text/javascript," + quote(bootstrap, safe="")


def _project_options(env, *, local=False):
    # Node resolves the entry point before its imports. Opening the actual
    # script must not require enumerating the user's private parent folders.
    options = env.get("NODE_OPTIONS", "").strip()
    if not any(arg.replace("_", "-") in {"--preserve-symlinks-main", "--no-preserve-symlinks-main"}
               for arg in options.split()):
        options += " --preserve-symlinks-main"
    # The native Node test runner launches its test children before ESM
    # imports. Require the same bundled adapter at process startup.
    driver = Path(__file__).with_name("project_node_stdio.mjs")
    preload = f'--require="{driver.as_posix()}"' if local else _node_project_preload()
    env["NODE_OPTIONS"] = (options + " " + preload).strip()


def package_caches(temp, *, local_windows=False):
    """Keep package tools and their post-install processes on the same writable cache."""
    cache = temp / "package-cache"
    # electron/install.js accepts electron_config_cache. electron-builder's
    # @electron/get can ignore both overrides and derive its path from LOCALAPPDATA.
    electron = "electron/Cache" if local_windows else "electron"
    values = {key: str(cache / folder) for key, folder in (
        ("npm_config_cache", "npm"), ("PNPM_HOME", "pnpm"), ("ELECTRON_CACHE", electron),
        ("electron_config_cache", electron), ("ELECTRON_BUILDER_CACHE", "electron-builder"),
        ("PIP_CACHE_DIR", "pip"), ("XDG_CACHE_HOME", "xdg"),
    )}
    if local_windows:
        values["LOCALAPPDATA"] = str(cache)
    return values


def exec_env(policy: IsolationPolicy | None, base: dict[str, str]) -> dict[str, str]:
    """Return the env passed to a child. Clean mode cannot inherit secrets."""
    env = dict(base)
    full_access = host_paths_allowed()
    if policy is None:
        if full_access:
            env["FORCHAT_SANDBOX"] = "none"
        return env
    if policy.env == "clean":
        from .env_scrub import clean_environ

        env = clean_environ()
    if isinstance(policy, LocalDevelopment):
        env["FORCHAT_SANDBOX"] = "none"
        if os.name == "nt" and _LOCAL_WRITE.get() and bound_workspace() and not full_access:
            env.update(FORCHAT_SANDBOX="acl", FORCHAT_SANDBOX_PROJECT="1", FORCHAT_SANDBOX_MODE="local-write")
            _project_options(env, local=True)
        return env
    if full_access:
        env["FORCHAT_SANDBOX"] = "none"
    elif policy.filesystem in ("read_only", "workspace", "temp"):
        env["FORCHAT_SANDBOX"] = "acl"
        env["FORCHAT_SANDBOX_MODE"] = "read-only" if policy.filesystem == "read_only" else "workspace-write"
    if policy.network == "none":
        env["FORCHAT_SANDBOX"] = "appcontainer"
        env["FORCHAT_SANDBOX_MODE"] = (
            "read-only" if policy.filesystem == "read_only" else "workspace-write"
        )
    if policy.timeout_seconds is not None:
        env["FORCHAT_ISOLATION_TIMEOUT"] = str(policy.timeout_seconds)
    if policy.memory_mb is not None:
        env["FORCHAT_ISOLATION_MEMORY_MB"] = str(policy.memory_mb)
    if isinstance(policy, ProjectIsolation):
        env.pop("FORCHAT_COMMAND_WITNESS", None)
        env["FORCHAT_SANDBOX"] = "appcontainer"
        env["FORCHAT_SANDBOX_PROJECT"] = "1"
        env["FORCHAT_SANDBOX_NETWORK"] = "allow" if policy.network == "egress" else "none"
        env.pop("FORCHAT_SANDBOX_READ_ROOTS", None)
        _project_options(env)
    return env
