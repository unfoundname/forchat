"""受控进程出口：生产代码里所有进程创建都必须走这里。

统一处理：

- 环境：`scrub=True` 走 `env_scrub.clean_environ`，避免子进程看到密钥；
- ACL 沙箱：`sandbox=True` 且 `FORCHAT_SANDBOX=acl` 时，经 `forchat.sandbox_win` 启动；
- 取消：`worker_id` 登记到注册表，`cancel_worker` 一次性 kill；
- 限额：`memory_mb` 给进程挂 Job Object；安装失败 fail-closed。
- 窗口：Windows 上后台命令默认不创建控制台窗口。

`tests/test_layering.py` 禁止其他模块直接调用 `subprocess.Popen/run/...`。
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path

from .env_scrub import clean_environ
from .memory_job import (
    CREATE_SUSPENDED,
    MemoryJobError,
    create_owned_job,
    create_process_job,
    process_ids,
    resume_initial_thread,
)
from .memory_job import assign as assign_memory_job
from .memory_job import close as close_memory_job
from .memory_job import terminate as terminate_memory_job


class MemoryQuotaError(RuntimeError):
    """内存硬配额安装失败；调用方必须 fail-closed。"""

_LOCK = threading.Lock()
_REGISTRY: dict[object, set[subprocess.Popen]] = {}
_OBSERVER: ContextVar[object | None] = ContextVar("worker_process_owner", default=None)


@contextmanager
def worker_processes():
    """Share the existing registry without conflating same-named workers across runs."""
    owner = object()
    token = _OBSERVER.set(owner)

    def current():
        with _LOCK:
            return tuple(_REGISTRY.get(owner, ()))

    try:
        yield current
    finally:
        _OBSERVER.reset(token)
        with _LOCK:
            remaining = _REGISTRY.pop(owner, ())
        for proc in remaining:
            with suppress(OSError):
                kill_tree(proc)


def _wrap_sandbox(cmd: list[str], cwd: Path, env: dict[str, str] | None):
    workspace = ((env or {}).get("FORCHAT_SANDBOX_WORKSPACE")
                 or os.environ.get("FORCHAT_SANDBOX_WORKSPACE") or str(cwd))
    mode = ((env or {}).get("FORCHAT_SANDBOX_MODE")
            or os.environ.get("FORCHAT_SANDBOX_MODE", "workspace-write"))
    temp = Path(workspace) / ".forchat-sandbox-tmp"
    envv = dict(env or clean_environ())
    envv["TMP"] = str(temp)
    envv["TEMP"] = str(temp)
    if mode == "local-write":
        from .isolation import package_caches

        envv.update(package_caches(temp, local_windows=True))
    if envv.get("FORCHAT_SANDBOX_PROJECT") == "1":
        envv.pop("PYTHONPATH", None)
    else:
        envv["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    module = ("forchat.sandbox_appcontainer"
              if ((env or {}).get("FORCHAT_SANDBOX") or os.environ.get("FORCHAT_SANDBOX")) == "appcontainer"
              else "forchat.sandbox_win")
    if getattr(sys, "frozen", False):
        flag = "--sandbox-appcontainer" if module.endswith("sandbox_appcontainer") else "--sandbox-acl"
        launcher = [sys.executable, flag]
    else:
        # Import the trusted launcher without resolving any modules from the candidate cwd.
        bootstrap = "import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module(sys.argv.pop(1),run_name='__main__')"
        launcher = [sys.executable, "-I", "-c", bootstrap, str(Path(__file__).resolve().parents[1]), module]
    return [
        *launcher,
        "--workspace", workspace, "--mode", mode,
        *(["--cwd", str(cwd)] if envv.get("FORCHAT_SANDBOX_PROJECT") == "1" else []), "--", *cmd,
    ], envv


def _acl_enabled(env: dict[str, str] | None) -> bool:
    flag = ((env or {}).get("FORCHAT_SANDBOX") or os.environ.get("FORCHAT_SANDBOX"))
    return sys.platform == "win32" and flag in {"acl", "appcontainer"}


def windows_child_flags(creationflags: int) -> int:
    """Keep the caller's explicit console mode and hide background consoles by default."""
    if sys.platform != "win32":
        return creationflags
    if creationflags & (subprocess.CREATE_NEW_CONSOLE | subprocess.DETACHED_PROCESS):
        return creationflags
    return creationflags | subprocess.CREATE_NO_WINDOW


def windows_sandbox_flags(program: str, flags: int, startup) -> int:
    if sys.platform != "win32":
        return flags
    if os.environ.pop("FORCHAT_WORKER_SHOW_CONSOLE", None) == "1":
        return flags | subprocess.CREATE_NEW_CONSOLE
    if Path(program).stem.lower() in {"powershell", "pwsh", "cmd"}:
        # Nested native commands inherit the hidden console of their shell.
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        return flags | subprocess.CREATE_NEW_CONSOLE
    return windows_child_flags(flags)


def spawn(
    cmd: list[str],
    *,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
    scrub: bool = False,
    sandbox: bool = False,
    worker_id: str | None = None,
    memory_mb: int | None = None,
    run_job: object | None = None,
    stdin=None,
    input_handle: int | None = None,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text: bool = True,
    encoding: str = "utf-8",
    errors: str = "replace",
    bufsize: int = -1,
    creationflags: int = 0,
    show_window: bool = False,
    preexec_fn=None,
    own_tree: bool = False,
) -> subprocess.Popen:
    envv = clean_environ() if scrub else (dict(env) if env is not None else None)
    if envv is None:
        envv = dict(os.environ)
    # Electron's stdin is a private lifetime channel. A child inheriting this pipe can
    # consume a quit request or block indefinitely probing it. Preserve explicit PTYs/pipes.
    if os.environ.get("FORCHAT_DESKTOP_CONTROL") == "stdin":
        if stdin is None:
            stdin = subprocess.DEVNULL
        envv.pop("FORCHAT_DESKTOP_CONTROL", None)
    # 唯一出口的红利：所有子进程统一 UTF-8 模式，避免 Windows 控制台/代码页把中文变成
    # GBK 解码错误（pytest 不设 PYTHONUTF8 时，worker/远程 agent 会直接失败）。
    envv["PYTHONUTF8"] = "1"
    envv.setdefault("PYTHONIOENCODING", "utf-8")
    if sandbox:
        # Imports performed by validation and worker tools should not write
        # incidental .pyc artifacts into the candidate workspace.
        envv.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    envv.pop("FORCHAT_WORKER_SHOW_CONSOLE", None)
    if sandbox and _acl_enabled(envv):
        cmd, envv = _wrap_sandbox(cmd, Path(cwd or os.getcwd()), envv)
        if show_window:
            envv["FORCHAT_WORKER_SHOW_CONSOLE"] = "1"
        if envv.get("FORCHAT_SANDBOX_PROJECT") == "1":
            cwd = Path(sys.executable).parent  # The trusted launcher must not resolve helpers in the candidate.
    elif show_window and sys.platform == "win32":
        creationflags |= subprocess.CREATE_NEW_CONSOLE
    if run_job is not None and sys.platform != "win32":
        raise MemoryJobError("run-level memory job requires Windows")
    windows_job = sys.platform == "win32" and (own_tree or sandbox or run_job is not None or bool(memory_mb))
    if windows_job:
        resume_child = not (creationflags & CREATE_SUSPENDED)
        creationflags |= CREATE_SUSPENDED
    startupinfo = None
    if sys.platform == "win32" and input_handle is not None:
        startupinfo = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [input_handle]})
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=envv,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        startupinfo=startupinfo,
        text=text,
        encoding=encoding,
        errors=errors,
        bufsize=bufsize,
        creationflags=windows_child_flags(creationflags),
        start_new_session=own_tree and sys.platform != "win32",
        preexec_fn=preexec_fn,
    )
    if own_tree and sys.platform != "win32":
        setattr(proc, "_forchat_group", proc.pid)
    if worker_id:
        with _LOCK:
            _REGISTRY.setdefault(worker_id, set()).add(proc)
    if windows_job:
        try:
            if run_job is not None:
                assign_memory_job(run_job, proc.pid)
            if own_tree or sandbox or run_job is None:
                setattr(proc, "_forchat_job", _windows_memory_job(proc, memory_mb))
            if resume_child:
                resume_initial_thread(proc.pid)
        except Exception as exc:
            with suppress(OSError):
                kill_tree(proc)
            with suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=2)
            release(proc)
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    with suppress(OSError):
                        pipe.close()
            error_type = MemoryJobError if run_job is not None else MemoryQuotaError
            if isinstance(exc, error_type):
                raise
            raise error_type(str(exc)) from exc
    if sandbox and (observer := _OBSERVER.get()) is not None:
        with _LOCK:
            _REGISTRY.setdefault(observer, set()).add(proc)
    return proc


def release(proc: subprocess.Popen) -> None:
    """注销进程并关掉它的 Job Object 句柄（运行结束后调用）。"""
    with _LOCK:
        for key, registry in list(_REGISTRY.items()):
            registry.discard(proc)
            if not registry:
                del _REGISTRY[key]
        job = getattr(proc, "_forchat_job", None)
        if job:
            delattr(proc, "_forchat_job")
            close_memory_job(job)


def kill_worker(worker_id: str) -> int:
    with _LOCK:
        procs = list(_REGISTRY.get(worker_id, ()))
    killed = 0
    for proc in procs:
        if getattr(proc, "_forchat_job", None) or proc.poll() is None:
            kill_tree(proc)
            killed += 1
    return killed


def kill_tree(proc: subprocess.Popen) -> None:
    """杀掉 proc 及其子进程；Windows 优先用 Job Object，避免服务器子进程占住管道。"""
    if sys.platform == "win32":
        with _LOCK:
            job = getattr(proc, "_forchat_job", None)
            if terminate_memory_job(job):
                return
    elif group := getattr(proc, "_forchat_group", None):
        setattr(proc, "_forchat_group", None)
        with suppress(ProcessLookupError):
            os.killpg(group, signal.SIGKILL)
        return
    if proc.poll() is None:
        proc.kill()


def owned_process_ids(proc) -> set[int]:
    """Use the same ownership boundary for discovery and stopping, even after a wrapper exits."""
    if proc is None:
        return set()
    if sys.platform == "win32":
        with _LOCK:
            job = getattr(proc, "_forchat_job", None)
            return process_ids(job) if job else set()
    import psutil

    if proc.poll() is not None:
        return set()
    try:
        return {proc.pid, *(child.pid for child in psutil.Process(proc.pid).children(recursive=True))}
    except psutil.Error:
        return set()


def terminal_pid(proc):
    """The PowerShell driver can live below a supervised Windows launcher."""
    return getattr(proc, "_forchat_terminal_pid", proc.pid)


@contextmanager
def terminal_handle(proc, access, *, pid=None):
    """Pin the driver before checking ownership so PID reuse cannot change the target."""
    if sys.platform != "win32":
        raise OSError("Native terminal handles require Windows")
    import _winapi

    if pid is None:
        pid = terminal_pid(proc)
    if not pid:
        raise ValueError("终端尚未就绪。")
    handle = _winapi.OpenProcess(access, False, pid)
    try:
        if pid != proc.pid and pid not in owned_process_ids(proc):
            raise ValueError("原终端已经结束。")
        yield handle
    finally:
        _winapi.CloseHandle(handle)


def bind_terminal(proc, pid, lifetime) -> bool:
    """Pin the verified shell at startup. A stop can empty the job before the shell exits."""
    if pid != proc.pid:
        if sys.platform != "win32":
            return False
        import _winapi

        try:
            proc._forchat_driver_exit = lifetime.enter_context(
                terminal_handle(proc, _winapi.SYNCHRONIZE, pid=pid)
            )
        except (OSError, ValueError, MemoryJobError):
            return False
    proc._forchat_terminal_pid = pid
    return True


def stop_terminal(proc, timeout: float) -> None:
    """Reap both the launcher and the actual shell within one shutdown budget."""
    deadline = time.monotonic() + timeout
    with suppress(OSError):
        kill_tree(proc)
    with suppress(OSError, subprocess.TimeoutExpired):
        proc.wait(timeout=max(0, deadline - time.monotonic()))
    if sys.platform == "win32" and (driver := getattr(proc, "_forchat_driver_exit", None)) is not None:
        import _winapi

        with suppress(OSError):
            _winapi.WaitForSingleObject(driver, max(0, int((deadline - time.monotonic()) * 1000)))


def child_branch(pid: int, parents: dict[int, int]) -> int:
    """Find the highest surviving ancestor inside a shell, excluding the shell itself."""
    seen = set()
    while pid not in seen and parents.get(pid) in parents:
        seen.add(pid)
        pid = parents[pid]
    return pid


def stop_new_children(proc, prior: set[int]) -> None:
    """An interrupted command can leave a launcher or a detached server in the persistent job."""
    if proc is None:
        return
    import psutil

    parents, identities = {}, {}
    for pid in owned_process_ids(proc) - {proc.pid, terminal_pid(proc)}:
        try:
            item = psutil.Process(pid)
            parents[pid] = item.ppid()
            identities[pid] = child_identity(item)
        except psutil.Error:
            continue
    for pid, identity in identities.items():
        if pid not in prior and child_branch(pid, parents) == pid:
            with suppress(ValueError, OSError):
                stop_child(proc, identity)


def stop_child(proc, identity: str) -> None:
    """Re-check both the birth time and the live job before stopping a specific subtree."""
    import psutil

    if proc is None:
        raise ValueError("终端已结束。")
    try:
        number = identity.partition(":")[0]
        pid = int(number) if number.isdecimal() and len(number) <= 10 else 0
        if pid and pid not in (proc.pid, terminal_pid(proc)) and pid in owned_process_ids(proc):
            child = psutil.Process(pid)
            if child_identity(child) != identity:
                raise ValueError("进程已更换，未执行停止。")
            descendants = child.children(recursive=True)
            family = owned_process_ids(proc) - {proc.pid, terminal_pid(proc)}
            if child.pid not in family or not child.is_running():
                raise ValueError("该进程已结束或已离开此终端。")
            # Stop the supervisor first so it cannot immediately replace a killed server.
            for item in [child, *descendants]:
                with suppress(psutil.NoSuchProcess):
                    if item.pid in family and item.is_running():
                        item.terminate()
            return
    except psutil.NoSuchProcess:
        pass
    except psutil.Error as exc:
        raise ValueError("无法结束该终端的子进程。") from exc
    raise ValueError("该进程已结束或不再属于这个终端。")


def child_identity(child):
    return f"{child.pid}:{child.create_time():.7f}"


def run_simple(
    cmd: list[str],
    *,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
    scrub: bool = False,
    timeout: float = 30,
) -> subprocess.CompletedProcess:
    """不登记的短命令（例如 icacls），供沙箱安装等内部使用。"""
    proc = spawn(cmd, cwd=cwd, env=env, scrub=scrub, sandbox=False)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
    return subprocess.CompletedProcess(cmd, proc.returncode, out or "", err or "")


def _windows_memory_job(proc: subprocess.Popen, memory_mb: int | None):
    job = create_process_job(memory_mb) if memory_mb else create_owned_job()
    try:
        assign_memory_job(job, proc.pid)
    except Exception:
        close_memory_job(job)
        raise
    return job
