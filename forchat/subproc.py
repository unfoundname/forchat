"""受限子进程：给 bash / git 一个"更小"的运行环境，并支持硬中断。

五件事：

1. **脱敏环境**：走 `env_scrub.clean_environ`，子进程看不到 API_KEY；
2. **超时**：超时抛 `TimeoutExpired`；
3. **内存上限**（硬配额）：Windows Job Object / POSIX `setrlimit`；安装失败则 fail-closed；
4. **CPU 时间上限**（仅 POSIX）：`RLIMIT_CPU`；
5. **可取消**：worker 被 stop 时，`cancel_worker(worker_id)` 直接 kill 该 worker 正在跑的子进程。

进程创建本身统一走 `forchat.exec.spawn`（唯一出口；ACL 沙箱也在那里挂）。
注意：这不是沙箱。它限制资源、支持杀子进程，不隔离文件系统与网络。
"""
from __future__ import annotations

import contextlib
import contextvars
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import exec as exec_mod
from .env_scrub import clean_environ

MEMORY_MB = int(os.environ.get("FORCHAT_MEMORY_MB", "512"))

_CURRENT: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "forchat_worker", default=None
)
_JOB_STOP = contextvars.ContextVar("tool_job_stop", default=None)
_CANCELS: dict[str, threading.Event] = {}


@contextlib.contextmanager
def job_cancellation(event):
    """Additional per-command cancellation, never a replacement for the Worker stop."""
    token = _JOB_STOP.set(event)
    try:
        yield
    finally:
        _JOB_STOP.reset(token)


def _stopped(cancel):
    job = _JOB_STOP.get()
    return (cancel is not None and cancel.is_set()) or (job is not None and job.is_set())

_LOCK = threading.Lock()


class Cancelled(RuntimeError):
    """worker 被停止，正在跑的子进程被 kill。"""


def effective_memory_mb(memory_mb=None, isolation=None):
    from .isolation import LocalDevelopment, current, memory_limit

    policy = isolation if isolation is not None else current()
    limit = memory_limit() if memory_mb is None else memory_mb
    policy_limit = getattr(policy, "memory_mb", None)
    if policy_limit is not None:
        return min(limit or policy_limit, policy_limit)
    if limit is None and isinstance(policy, LocalDevelopment):
        return int(os.environ.get("FORCHAT_MEMORY_MB") or 0)
    return MEMORY_MB if limit is None else limit


class SandboxUnavailable(RuntimeError):
    """沙箱安装失败（fail-closed）：命令没有在无约束环境下执行。"""


@contextlib.contextmanager
def worker_context(worker_id: str):
    with _LOCK:
        _CANCELS.setdefault(worker_id, threading.Event())
    token = _CURRENT.set(worker_id)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def cancel_worker(worker_id: str) -> int:
    """置取消位并 kill 该 worker 名下的所有子进程。返回 kill 掉的数量。"""
    with _LOCK:
        event = _CANCELS.setdefault(worker_id, threading.Event())
        event.set()
    return exec_mod.kill_worker(worker_id)


def run(cmd: list[str], cwd: Path, timeout: float, memory_mb: int | None = None,
        env: dict[str,str] | None = None, isolation: object | None = None, *,
        exclude_env_prefixes: tuple[str,...] = (), env_defaults: dict[str,str] | None = None,
        show_window: bool = False) -> subprocess.CompletedProcess:
    from .process_environment import launch_environment
    with launch_environment(cwd, timeout) as scoped:
        return _run(cmd, cwd, timeout, memory_mb, env, isolation, exclude_env_prefixes=exclude_env_prefixes,
                    env_defaults=env_defaults, scoped_env=scoped, show_window=show_window)


def _run(
    cmd: list[str],
    cwd: Path,
    timeout: float,
    memory_mb: int | None = None,
    env: dict[str, str] | None = None,
    isolation: object | None = None,
    *,
    exclude_env_prefixes: tuple[str, ...] = (),
    env_defaults: dict[str, str] | None = None,
    scoped_env: dict[str, str],
    show_window: bool = False,
) -> subprocess.CompletedProcess:
    """执行命令并施加超时/内存上限/取消。超时抛 TimeoutExpired，取消抛 Cancelled。"""
    proc, timeout = _start(
        cmd, cwd, timeout, memory_mb, env, isolation, exclude_env_prefixes=exclude_env_prefixes,
        env_defaults=env_defaults, scoped_env=scoped_env, show_window=show_window,
    )
    cancel = _cancel_event()
    deadline = time.monotonic() + timeout

    def _kill_and_drain():
        """先杀整棵树，再限时收尸；否则服务器子进程占着管道会永久卡住。"""
        exec_mod.kill_tree(proc)
        try:
            return proc.communicate(timeout=2)
        except subprocess.TimeoutExpired as drain_timeout:
            return drain_timeout.output, drain_timeout.stderr

    try:
        while True:
            if _stopped(cancel):
                raise Cancelled("worker stopped")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(cmd, timeout)
            try:
                out, err = proc.communicate(timeout=min(0.2, remaining))
            except subprocess.TimeoutExpired:
                if getattr(proc, "_forchat_job", None) and proc.poll() is not None:
                    # The command returned but a descendant still holds our output pipe.
                    exec_mod.kill_tree(proc)
                continue
            if _stopped(cancel):
                raise Cancelled("worker stopped")
            if proc.returncode == 127 and (
                "forchat-acl-run:" in (err or "")
                or "forchat-appcontainer-run:" in (err or "")
            ):
                raise SandboxUnavailable((err or "").strip()[-600:])
            return subprocess.CompletedProcess(cmd, proc.returncode, out or "", err or "")
    except subprocess.TimeoutExpired as exc:
        exc.output, exc.stderr = _kill_and_drain()
        raise
    except BaseException:
        _kill_and_drain()
        raise
    finally:
        exec_mod.release(proc)


def _cancel_event() -> threading.Event | None:
    worker_id = _CURRENT.get()
    return _CANCELS.get(worker_id) if worker_id else None


def check_cancelled() -> None:
    cancel = _cancel_event()
    if _stopped(cancel):
        raise Cancelled("worker stopped")


def command_timeout(timeout: float, policy) -> float:
    limit = getattr(policy, "timeout_seconds", None)
    return min(timeout, float(limit)) if limit is not None else timeout


def start_session(cmd: list[str], cwd: Path, timeout: float, env_defaults: dict[str, str], *,
                  input_handle: int | None = None, interactive: bool = False) -> subprocess.Popen:
    """Keep local shell control traffic separate from the stdin inherited by project programs."""
    check_cancelled()
    proc, _ = _start(cmd, cwd, timeout, None, None, None, env_defaults=env_defaults,
                     stdin=subprocess.PIPE if input_handle is None or interactive else subprocess.DEVNULL,
                     input_handle=input_handle)
    return proc


def _start(cmd, cwd, timeout, memory_mb, env, isolation, *, exclude_env_prefixes=(), env_defaults=None,
           scoped_env=None, show_window=False, stdin=None, input_handle=None) -> tuple[subprocess.Popen, float]:
    from .isolation import (
        LocalDevelopment,
        ProjectIsolation,
        bound_workspace,
        current,
        host_paths_allowed,
        run_job,
    )

    policy = isolation if isolation is not None else current()
    if input_handle is not None and (sys.platform != "win32" or not isinstance(policy, LocalDevelopment)):
        raise SandboxUnavailable("a dedicated input handle requires a local Windows session")
    if isinstance(current(), ProjectIsolation) and isolation is not None and isolation != current():
        raise SandboxUnavailable("cannot replace the bound project process policy")
    run_memory_job = run_job()
    if isinstance(policy, ProjectIsolation) and sys.platform != "win32":
        raise SandboxUnavailable("project process isolation requires a configured project sandbox")
    project = isinstance(policy, (ProjectIsolation, LocalDevelopment))
    project_root = bound_workspace() if project else None
    if project and (
        project_root is None or not Path(cwd).resolve().is_relative_to(project_root.resolve())
    ):
        raise SandboxUnavailable("project command requires a working directory inside its bound workspace")
    if policy is not None:
        if getattr(policy, "process", "child") == "none":
            raise SandboxUnavailable("isolation policy forbids child processes")
        if getattr(policy, "filesystem", "workspace") == "none":
            raise SandboxUnavailable("isolation policy forbids filesystem access")
        if getattr(policy, "network", "egress") == "none":
            if sys.platform != "win32":
                raise SandboxUnavailable("network isolation requires Windows AppContainer")
            # AppContainer is selected by isolation.exec_env below; it has no
            # internetClient capability, so the child cannot reach the network.
        timeout = command_timeout(timeout, policy)
        if getattr(policy, "env", "clean") == "clean":
            env = None
    limit_mb = effective_memory_mb(memory_mb, policy)
    scrub = env is None
    envv = clean_environ() if scrub else dict(env or {})
    if policy is not None or host_paths_allowed():
        from .isolation import exec_env

        scrub = False
        envv = exec_env(policy, envv)
        envv["FORCHAT_SANDBOX_WORKSPACE"] = str(project_root or cwd)
    if env_defaults:
        for key, value in env_defaults.items():
            if isinstance(policy, ProjectIsolation) and key.lower() in {
                "npm_config_cache", "electron_cache", "electron_config_cache", "electron_builder_cache",
                "pnpm_home", "pip_cache_dir", "xdg_cache_home"
            }:
                if project_root is None or not Path(value).resolve().is_relative_to(project_root):
                    raise SandboxUnavailable("project cache must stay inside the bound workspace")
                envv[key] = value
            else:
                envv.setdefault(key, value)
        scrub = False
    if scoped_env:
        envv.update(scoped_env)
        scrub = False
    if scoped_env is not None:
        from .automation_media import prepare_automated_process
        cmd = prepare_automated_process(cmd, envv)
        scrub = False
    from .secrets_runtime import current_secrets

    secrets = current_secrets()
    if secrets:
        envv.update(secrets)
        scrub = False
    if exclude_env_prefixes:
        prefixes = tuple(prefix.upper() for prefix in exclude_env_prefixes)
        envv = {key: value for key, value in envv.items() if not key.upper().startswith(prefixes)}
        # Preserve this final, policy-derived environment when spawning the child.
        scrub = False
    worker_id = _CURRENT.get()

    def _preexec() -> None:                     # pragma: no cover - Windows 走不到
        import resource

        if limit_mb:
            limit = limit_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))  # type: ignore[attr-defined]
        cpu = max(1, int(timeout))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))  # type: ignore[attr-defined]

    try:
        proc = exec_mod.spawn(
            cmd,
            cwd=cwd,
            env=envv,
            scrub=scrub,
            sandbox=True,
            worker_id=worker_id,
            memory_mb=limit_mb,
            run_job=run_memory_job,
            **({"stdin": stdin} if stdin is not None else {}),
            **({"input_handle": input_handle} if input_handle is not None else {}),
            show_window=show_window,
            preexec_fn=None if sys.platform == "win32" else _preexec,
        )
    except exec_mod.MemoryQuotaError as exc:
        raise SandboxUnavailable(f"memory quota failed: {exc}") from exc
    except exec_mod.MemoryJobError as exc:
        raise SandboxUnavailable(f"run memory quota failed: {exc}") from exc
    return proc, timeout
