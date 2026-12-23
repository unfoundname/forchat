"""Persistent Windows PowerShell, with a separate result for each submitted command."""

from __future__ import annotations

import base64
import codecs
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager, suppress
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from typing import IO, Any, Callable

from . import exec as processes
from . import subproc
from .isolation import LocalDevelopment, current, resolve_cwd
from .powershell_protocol import COMMAND, LOOP
from .terminal_provider import TerminalSession

_SESSION: ContextVar[TerminalSession | None] = ContextVar("forchat_powershell", default=None)
_CAPTURE_LIMIT = 2_000_000


class _StopSignal:
    """A Ctrl+C request interrupts the current runspace pipeline, not the whole shell."""

    name: str
    dll: Any
    handle: int | None

    def __init__(self):
        if sys.platform != "win32":
            raise OSError("PowerShell interruption requires Windows")
        from ctypes import wintypes as w

        self.name = "Local\\ForChat-" + uuid.uuid4().hex
        self.dll = ctypes.WinDLL("kernel32", use_last_error=True)
        self.dll.CreateEventW.argtypes = [w.LPVOID, w.BOOL, w.BOOL, w.LPCWSTR]
        self.dll.CreateEventW.restype = w.HANDLE
        self.dll.SetEvent.argtypes = self.dll.CloseHandle.argtypes = [w.HANDLE]
        self.handle = self.dll.CreateEventW(None, False, False, self.name)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def set(self):
        if self.handle:
            self.dll.SetEvent(self.handle)

    def close(self):
        if self.handle:
            self.dll.CloseHandle(self.handle)
            self.handle = None


@contextmanager
def worker_shell_scope(stopped: Callable[[], bool] | None = None, *, bind=None, provider=None, inherit=None):
    session = TerminalSession(provider, stopped=stopped, bind=bind,
                              environment=inherit[1] if inherit else None)
    if inherit:
        session._cwd = inherit[0]
    token = _SESSION.set(session)
    try:
        yield
    finally:
        _SESSION.reset(token)
        if session.terminal is not None:
            session.terminal.finish()
        else:
            session.close()


def worker_shell() -> TerminalSession | None:
    return _SESSION.get()


def publish_command(function):
    """Observe one invocation in place, including direct argv and managed preview requests."""
    @wraps(function)
    def observed(command, *args, **kwargs):
        shell = worker_shell()
        terminal = shell.attach() if shell else None
        if terminal is None:
            return function(command, *args, **kwargs)
        terminal.begin(command, kwargs.get("cwd", args[0] if args else ""))
        result = None
        try:
            result = function(command, *args, **kwargs)
            return result
        finally:
            terminal.complete(result)

    return observed


class _Reply:
    def __init__(self, interactive=False):
        self.signal = _StopSignal() if interactive else None
        self.operator_input: IO[str] | None = None
        self.marker = "FORCHAT-PS-" + uuid.uuid4().hex
        self.output: dict[str, list[str]] = {"stdout": [], "stderr": []}
        self.sizes = dict.fromkeys(self.output, 0)
        self.finished: set[str] = set()
        self.result = None
        self.write_error: Exception | None = None

    def input_handle(self, proc):
        """Give just one manual command a pipe. Unattended programs still inherit EOF."""
        if sys.platform != "win32":
            raise OSError("Terminal input handles require Windows")
        import _winapi
        import msvcrt
        from multiprocessing import reduction

        read_fd, write_fd = os.pipe()
        try:
            self.operator_input = os.fdopen(write_fd, "w", encoding="utf-8", newline="\n")
            with processes.terminal_handle(proc, _winapi.PROCESS_DUP_HANDLE) as handle:
                if proc.poll() is not None:
                    raise ValueError("原终端已经结束。")
                return str(reduction.duplicate(msvcrt.get_osfhandle(read_fd), handle, inheritable=True))
        finally:
            os.close(read_fd)

    def receive(self, channel: str, line: str) -> None:
        if channel in self.finished:
            return
        if line.startswith(self.marker):
            self.finished.add(channel)
            if channel == "stdout":
                self.result = json.loads(line[len(self.marker) :])
            return
        remaining = max(0, _CAPTURE_LIMIT - self.sizes[channel])
        if remaining:
            self.output[channel].append(line[:remaining])
        self.sizes[channel] += len(line)

    def stream(self, name: str) -> str:
        output = "".join(self.output[name])
        if self.sizes[name] > _CAPTURE_LIMIT:
            return output + "\n[ForChat: 输出超过会话捕获上限]\n"
        return output.removesuffix("\n") if name in self.finished else output


class PowerShellSession:
    def __init__(self, stopped: Callable[[], bool] | None, *, output=None, environment=None):
        self._stopped = stopped
        self._output = output
        self.terminal: Any = None
        self.environment = environment
        self.cwd: Path | None = None
        self._proc: subprocess.Popen | None = None
        self._input: IO[str] | None = None
        self._changed = threading.Condition()
        self._reply: _Reply | None = None
        self._readers: list[threading.Thread] = []
        self._eof: set[str] = set()
        self._stdin_busy = threading.Lock()
        self._lifetime = ExitStack()
        self._hello: str | None = None

    def on_attach(self, terminal):
        self.terminal = terminal
        self._output = terminal.receive

    def execute(self, request):
        from .tools.run_command import _powershell_executable, _powershell_startup
        executable = _powershell_executable()
        if not executable:
            raise FileNotFoundError("找不到 PowerShell，请检查 Windows PowerShell 或 pwsh。")
        return self.run(executable, lambda: _powershell_startup("python python3 python.exe python3.exe"),
                        request["command"], Path(request["cwd"]), request["timeout"], request["defaults"])

    @property
    def interruptible(self):
        with self._changed:
            return bool(self._reply and self._reply.signal)

    @property
    def process(self):
        return self._proc

    @property
    def pid(self):
        proc = self._proc
        return processes.terminal_pid(proc) if proc and proc.poll() is None else None

    def interrupt(self):
        with self._changed:
            if self._reply and self._reply.signal:
                self._reply.signal.set()
                return True
        return False

    def terminate(self):
        """Wake a blocked terminal when the owner closes the entire task."""
        proc = self._proc
        if proc is not None:
            processes.kill_tree(proc)

    def stop_child(self, identity):
        processes.stop_child(self._proc, identity)

    def send_input(self, text: str):
        proc = self._proc
        reply = self._reply
        stdin = (reply.operator_input or proc.stdin) if proc and reply else None
        if not self._output or not reply or not proc or not stdin or proc.poll() is not None:
            raise ValueError("当前没有接收输入的命令。")
        if not self._stdin_busy.acquire(blocking=False):
            raise ValueError("进程还没有读取上次输入。")

        def send():
            try:
                if self._reply is reply and self._proc is proc:
                    stdin.write(text + "\n")
                    stdin.flush()
            except (OSError, ValueError):
                if self._reply is reply:
                    self._output("stderr", "进程已停止接收输入。\n")
            finally:
                self._stdin_busy.release()

        # A full stdin pipe must not block the stop button or another terminal.
        threading.Thread(target=send, daemon=True).start()

    def _chunks(self, pipe):
        if self._output is None:
            yield from iter(lambda: pipe.readline(65536), "")
            return
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        pending = ""
        while data := pipe.buffer.read1(16384):
            text = pending + decoder.decode(data)
            lines = text.split("\n")
            for line in lines[:-1]:
                yield line.removesuffix("\r") + "\n"
            pending = lines[-1]
            # Keep control frames, even partial ones, off the visible stream. Normal
            # prompts and progress without a trailing newline can be displayed now.
            if pending and not ("FORCHAT-PS-".startswith(pending) or pending.startswith("FORCHAT-PS-")):
                yield pending
                pending = ""
            if len(pending) > _CAPTURE_LIMIT:
                raise ValueError("PowerShell 控制帧过长")

    def _check_cancelled(self) -> None:
        subproc.check_cancelled()
        if self._stopped is not None and self._stopped():
            raise subproc.Cancelled("worker stopped")

    def _read(self, name: str, pipe) -> None:
        try:
            for line in self._chunks(pipe):
                if self._output and name == "stderr" and line == "#< CLIXML\n":
                    continue
                display = False
                with self._changed:
                    if self._hello and name == "stdout" and line.startswith(self._hello):
                        value = line[len(self._hello):].strip()
                        self._hello = None
                        proc = self._proc
                        pid = int(value) if value.isdecimal() and len(value) <= 10 else None
                        bound = proc and pid and processes.bind_terminal(proc, pid, self._lifetime)
                        if not bound and self._reply:
                            self._reply.write_error = RuntimeError("无法核对本机终端所属的进程。")
                        self._changed.notify()
                        continue
                    if self._reply is not None:
                        display = not line.startswith(self._reply.marker)
                        self._reply.receive(name, line)
                    elif self._output is not None:
                        display = not line.startswith("FORCHAT-PS-")
                    self._changed.notify()
                if display and self._output is not None:
                    self._output(name, line)
        finally:
            with self._changed:
                self._eof.add(name)
                self._changed.notify()

    def _write(self, stream, reply: _Reply, request: str) -> None:
        try:
            stream.write(request + "\n")
            stream.flush()
        except (OSError, ValueError) as exc:
            with self._changed:
                reply.write_error = exc
                self._changed.notify()

    def _start(self, executable: str, cwd: Path, timeout: float, defaults: dict) -> None:
        def launch(handle=None):
            local = "true" if handle is not None else "false"
            startup = f"$forchatLocal=${local}\n$forchatHandle='{handle}'\n"
            if handle is not None:
                # Before any project command runs, identify the actual terminal
                # for takeover and service tracking. Keep the launcher as job owner.
                self._hello = "FORCHAT-PS-" + uuid.uuid4().hex + ":"
                startup += f"[Console]::Out.WriteLine('{self._hello}' + $PID)\n"
            encoded = base64.b64encode((startup + LOOP).encode("utf-16-le")).decode("ascii")
            interactive = self._output is not None and (self.terminal is None or self.terminal.local)
            argv = [
                executable,
                "-NoProfile",
                *([] if interactive else ["-NonInteractive"]),
                "-OutputFormat",
                "Text",
                "-EncodedCommand",
                encoded,
            ]
            return subproc.start_session(
                argv, cwd, timeout, defaults, input_handle=handle,
                interactive=interactive and self.terminal is None,
            )

        if sys.platform == "win32" and isinstance(current(), LocalDevelopment):
            import msvcrt

            # A child like an interactive interpreter can otherwise consume the next
            # JSON request after a timeout. Give project processes ordinary EOF.
            read_fd, write_fd = os.pipe()
            self._input = os.fdopen(write_fd, "w", encoding="utf-8", newline="\n")
            try:
                os.set_inheritable(read_fd, True)
                proc = launch(msvcrt.get_osfhandle(read_fd))
                proc._forchat_terminal_pid = None
                self._proc = proc
            except BaseException:
                self._input.close()
                raise
            finally:
                os.close(read_fd)
        else:
            self._proc = launch()
            self._input = self._proc.stdin
        self._eof.clear()
        for name in ("stdout", "stderr"):
            reader = threading.Thread(target=self._read, args=(name, getattr(self._proc, name)), daemon=True)
            self._readers.append(reader)
            reader.start()

    def run(
        self,
        executable: str,
        prelude: Callable[[], str],
        script: str | list[str],
        cwd: Path,
        timeout: float,
        defaults: dict[str, str],
    ) -> subprocess.CompletedProcess:
        timeout = subproc.command_timeout(timeout, current())
        # The outer watchdog still reaps the entire job if the shell itself is stuck.
        deadline = time.monotonic() + timeout + (3 if isinstance(current(), LocalDevelopment) else 0)
        self._check_cancelled()
        session = worker_shell()
        attached = self.terminal is not None and session is not None and session.driver is self
        stoppable = self._output is not None and (self.terminal is None or self.terminal.local)
        reply = self._reply = _Reply(stoppable)
        try:
            setup = None
            if self._proc is None:
                if self.terminal is not None and not attached:
                    raise RuntimeError("原 Worker 终端已退出。请交还控制权。")
                # Pass host setup once on the existing request channel. Only the short
                # driver goes on the Windows command line, regardless of PATH length.
                setup = {"command": COMMAND, "prelude": prelude()}
                if not attached and self.environment is not None:
                    setup["environment"] = self.environment
                self._start(executable, cwd, timeout, defaults)
            proc = self._proc
            if proc is None:
                raise RuntimeError("PowerShell 已退出。")
            from .automation_media import terminal_media
            direct = isinstance(script, list)
            request = json.dumps(
                dict(
                    marker=reply.marker,
                    **terminal_media(script),
                    setup=setup,
                    script=None if direct else script,
                    local=isinstance(current(), LocalDevelopment),
                    argv=script if direct else None,
                    cwd=str(cwd),
                    timeoutMs=min(2_147_483_647, max(1, int(timeout * 1000))),
                    witness=defaults.get("FORCHAT_COMMAND_WITNESS"),
                    reflogAction=defaults.get("GIT_REFLOG_ACTION"),
                    stopSignal=reply.signal.name if reply.signal else None,
                    operator=stoppable and not attached,
                    operatorPipe=reply.input_handle(proc) if self.terminal is not None and not attached else None,
                    hidden=not isinstance(script, str) or "-nonewwindow" not in script.lower(),
                )
            )
            writer = threading.Thread(target=self._write, args=(self._input, reply, request), daemon=True)
            writer.start()
            status = None
            with self._changed:
                while len(reply.finished) != 2:
                    self._check_cancelled()
                    if (status := proc.poll()) is not None or len(self._eof) == 2:
                        break
                    if reply.write_error is not None:
                        raise reply.write_error
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(script, timeout)
                    self._changed.wait(min(remaining, 0.2))
            self._check_cancelled()
            if len(reply.finished) == 2 and reply.result is not None:
                saved, _ = resolve_cwd(reply.result["cwd"] or str(cwd))
                self.cwd = saved if saved is not None and saved.is_dir() else None
                if attached:
                    self.terminal.exit_code = reply.result["code"]
                if "environment" in reply.result:
                    self.environment = reply.result["environment"]
                if reply.result.get("timedOut"):
                    raise subprocess.TimeoutExpired(script, timeout)
                completed = subprocess.CompletedProcess(
                    script, reply.result["code"], reply.stream("stdout"), reply.stream("stderr")
                )
                setattr(completed, "earlier_exits", reply.result.get("steps") or [])
                return completed
            if status is None:
                # Both streams may reach EOF just before Windows publishes the process exit code.
                with suppress(subprocess.TimeoutExpired):
                    status = proc.wait(timeout=max(0, min(1, deadline - time.monotonic())))
            self.close()
            stderr = reply.stream("stderr")
            if status == 127 and ("forchat-appcontainer-run:" in stderr or "forchat-acl-run:" in stderr):
                raise subproc.SandboxUnavailable(stderr.strip()[-600:])
            stderr += "\nForChat: PowerShell 会话已退出，下条命令会新建会话。\n"
            return subprocess.CompletedProcess(
                script, status if status is not None else 1, reply.stream("stdout"), stderr
            )
        except BaseException as exc:
            if not (
                isinstance(exc, subprocess.TimeoutExpired) and reply.result and reply.result.get("timedOut")
            ):
                self.close()
            if isinstance(exc, subprocess.TimeoutExpired):
                exc.output = reply.stream("stdout").encode("utf-8")
                exc.stderr = reply.stream("stderr").encode("utf-8")
            raise
        finally:
            with self._changed:
                self._reply = None
                if reply.signal:
                    reply.signal.close()
            if reply.operator_input is not None:
                with suppress(OSError):
                    reply.operator_input.close()

    def close(self) -> None:
        with self._changed:
            proc, self._proc = self._proc, None
            lifetime = self._lifetime.pop_all()
            self.cwd = None
        if proc is None:
            lifetime.close()
            return
        try:
            with lifetime:
                processes.stop_terminal(proc, timeout=2)
        finally:
            processes.release(proc)
            for reader in self._readers:
                reader.join(timeout=0.2)
            for pipe in (self._input, proc.stdout, proc.stderr, proc.stdin):
                if pipe is None:
                    continue
                with suppress(OSError):
                    pipe.close()
            self._input = None
            self._readers.clear()
