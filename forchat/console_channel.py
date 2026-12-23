"""A single command channel shared by personal, background and attached worker terminals."""

from __future__ import annotations

import subprocess
import time
from collections import deque
from pathlib import Path
from threading import Event, Thread, Timer
from uuid import uuid4

from . import exec as processes
from . import subproc
from .isolation import LocalDevelopment, isolation_scope, workspace_scope
from .terminal_provider import TerminalSession
from .tools.run_command import powershell_defaults

_LOG_LIMIT = 384 * 1024
_HISTORY = 120
_BUSY = {"running", "stopping"}


class ConsoleConflict(ValueError):
    pass


class ConsoleChannel:
    attached = False

    def __init__(self, group, directory, name, *, script=None, environment=None, shell=None, provider=None):
        self.id = uuid4().hex
        self.log_id = uuid4().hex
        self.group = group
        self.name = name
        self.base = directory
        self.script = script
        self.initial_env = environment
        self.ending = Event()
        self.shell = shell or TerminalSession(provider or group.terminal_provider(), stopped=self.ending.is_set,
                                              output=self.write, environment=environment)
        self.provider = self.shell.provider
        self.state = "ready"
        self.command = ""
        self.started = self.finished = self.code = None
        self.history: deque[str] = deque(maxlen=_HISTORY)
        self.lines: deque[dict] = deque()
        self.size = self.order = 0
        self.generation = 0

    @property
    def cwd(self):
        return self.shell.cwd if self.shell and self.shell.cwd else self.base

    def write(self, kind, text, *, cwd=None):
        if not text:
            return
        with self.group.changed:
            self.order += 1
            row = {"seq": self.order, "kind": kind, "text": text}
            if cwd is not None:
                row["cwd"] = str(cwd)
            self.lines.append(row)
            self.size += len(text)
            while len(self.lines) > 1 and (self.size > _LOG_LIMIT or len(self.lines) > 6000):
                self.size -= len(self.lines.popleft()["text"])
            self.group.notify()

    def start(self, command):
        if self.state in _BUSY or self.ending.is_set():
            raise ConsoleConflict("这条命令仍在执行，请先中断或另开终端。")
        if not isinstance(command, str) or not command.strip() or len(command) > 65536 or "\0" in command:
            raise ValueError("请输入非空的终端命令，最多 65536 个字符。")
        self.record(command)
        try:
            Thread(target=self._execute, daemon=True).start()
        except RuntimeError:
            self.state = "failed"
            self.finished = time.time()
            self.write("stderr", "无法启动命令执行线程。\n")
            raise

    def record(self, command, *, directory=None, manual=True):
        self.generation += 1
        self.command = command
        self.state, self.started, self.finished, self.code = "running", time.time(), None, None
        if manual and (not self.history or self.history[-1] != command):
            self.history.append(command)
            while len(self.history) > 1 and sum(map(len, self.history)) > 96 * 1024:
                self.history.popleft()
        current = directory or self.cwd
        if self.attached:
            author = "你" if manual else "Worker"
            self.write("manual" if manual else "command", f"{author}> {command}\n", cwd=current)
            return
        location = str(current)
        if current.is_relative_to(self.group.root):
            tail = current.relative_to(self.group.root)
            location = self.group.root.name if not tail.parts else str(Path(self.group.root.name) / tail)
        self.write("command", f"{location}> {command}\n")

    def _execute(self):
        code, error = None, None
        prior = None
        try:
            prior = processes.owned_process_ids(self.shell.process)
            with workspace_scope(self.base if self.attached else self.cwd,
                                 allow_host_paths=not self.attached), isolation_scope(LocalDevelopment()):
                result = self.shell.execute(self.command, self.cwd, 2_147_000, powershell_defaults())
            code = result.returncode
            if self.shell.pid is None and result.stderr:
                error = result.stderr.strip().splitlines()[-1]
        except subproc.Cancelled:
            pass
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            error = str(exc)[:500] or "终端执行失败。"
        finally:
            with self.group.changed:
                cancelled = self.ending.is_set() or self.state == "stopping"
                self.code = 130 if cancelled else code
                self.finished = time.time()
                if cancelled:
                    if prior is not None and not self.ending.is_set():
                        try:
                            processes.stop_new_children(self.shell.process, prior)
                        except (RuntimeError, OSError):
                            self.write("stderr", "中断后无法核对所有进程，请查看后台进程。\n")
                    self.state = "stopped"
                    self.write("info", "命令已中断。\n")
                else:
                    self.state = "done" if code == 0 else "failed"
                    if error:
                        self.write("stderr", error + "\n")
                    if code:
                        self.write("stderr", f"退出码 {code}\n")
                if self.script is not None or self.ending.is_set():
                    self.shell.close()
                self.group.notify()
            self.group.services.wake()

    def interrupt(self):
        if self.state != "running":
            raise ConsoleConflict("命令已结束。")
        self.state = "stopping"
        self.group.notify()
        generation = self.generation
        if self.script is not None:
            self.ending.set()
            self.shell.terminate()
            return
        self.shell.interrupt()

        def watchdog():
            with self.group.changed:
                if self.generation == generation and self.state == "stopping":
                    self.write("info", "当前程序未响应中断，已结束该终端进程树。下次命令会打开新会话。\n")
                    self.shell.terminate()

        timer = Timer(4, watchdog)
        timer.daemon = True
        timer.start()

    def close(self):
        self.ending.set()
        if self.state in _BUSY:
            self.shell.terminate()
        else:
            self.shell.close()

    def brief(self):
        return {
            "id": self.id,
            "name": self.name,
            "terminalProvider": self.provider.provider,
            "terminalLabel": self.provider.metadata["label"],
            "canInput": bool(self.shell and self.shell.can_input),
            "background": self.script is not None,
            "state": self.state,
            "cwd": str(self.cwd),
            "pid": self.shell.pid if self.shell else None,
            "command": self.command,
            "startedAt": self.started,
            "finishedAt": self.finished,
            "exitCode": self.code,
            "generation": self.generation,
        }
