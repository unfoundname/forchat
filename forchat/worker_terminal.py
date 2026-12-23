"""A view of a Worker's real shell with an exclusive, cooperative ownership handoff."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .console_channel import _BUSY, ConsoleChannel, ConsoleConflict
from .isolation import LocalDevelopment, current, resolve_cwd
from .secrets_runtime import current_secrets, redact_secrets


class WorkerChannel(ConsoleChannel):
    attached = True

    def __init__(self, group, run_id, worker, shell):
        directory = Path(worker.workspace_path or group.root)
        super().__init__(group, directory, worker.id, shell=shell)
        self.run_id = run_id
        self.worker_id = worker.id
        self.delivery = worker.delivery
        self.template = worker.template
        self._label = shell.label or " ".join(redact_secrets(worker.task).split())[:46]
        self._protected = bool(current_secrets())
        self.local = isinstance(current(), LocalDevelopment) and not self._protected
        self.control = "worker"
        self.manual_count = 0
        self.notice = 0
        self.edit_notice = 0
        self.workspace_changes = 0
        self.changing = False
        self.command_dir = None
        self.exit_code: int | None = None
        self.streamed = False

    @property
    def title(self):
        if self.shell and self.shell.label:
            self._label = self.shell.label
        return f"{self.worker_id} · {self._label or self.template}"

    def identity(self):
        return {
            "id": self.id, "name": self.title, "run": self.run_id,
            "worker": self.worker_id, "delivery": self.delivery, "control": self.control,
        }

    def brief(self):
        restriction = None
        if not self.local:
            restriction = "此 Worker 使用临时凭据，仅显示脱敏结果" if self._protected else "隔离执行，仅供查看"
        elif self.control == "worker" and not self.shell.pid and self.state not in _BUSY:
            restriction = "当前没有可接管的本机终端进程"
        return {
            **super().brief(), **self.identity(),
            "cwd": str(self.command_dir or self.cwd),
            "readOnlyReason": restriction,
            "canTakeOver": bool(self.local and self.shell and self.shell.pid and not self.ending.is_set()),
            "canInterrupt": bool(self.shell and self.shell.interruptible),
        }

    def receive(self, kind, data):
        # The pipe reader runs outside the Worker's secret context. For injected
        # credentials we show only the final, redacted tool result on its own thread.
        if self._protected or self.ending.is_set():
            return
        with self.group.changed:
            self.streamed = True
            self.write(kind, data)

    def begin(self, command, cwd):
        text = command if isinstance(command, str) else json.dumps(command, ensure_ascii=False, default=str)
        work, _ = resolve_cwd(cwd or str(self.cwd)) if isinstance(cwd, str) else (None, None)
        with self.group.changed:
            if self.control == "operator":
                raise ConsoleConflict("该终端正由用户控制。")
            self.streamed = False
            self.exit_code = None
            self.command_dir = work
            self.record(redact_secrets(text)[:65536], directory=work, manual=False)

    def complete(self, result):
        with self.group.changed:
            text = redact_secrets(str(result)) if result is not None else "命令已取消或异常结束。"
            if not self.streamed or self.exit_code is None:
                self.write("stderr" if text.startswith("错误") else "stdout", text.rstrip() + "\n")
            code = self.exit_code
            if code is None:
                match = re.search(r"(?m)^exit=(-?\d+)$", text)
                code = int(match[1]) if match else int(result is None or text.startswith("错误"))
            self.code = code
            self.command_dir = None
            self.finished = time.time()
            self.state = "stopped" if code == 130 else "failed" if code else "done"
            self.write("info" if not code else "stderr", f"退出码 {code}\n")
            self.group.notify()

    def _transfer(self, mode, note):
        self.control = mode
        self.generation += 1
        self.write("info", note + "\n")

    def authorize(self, operation, generation):
        if generation != self.generation or type(generation) is not int:
            raise ConsoleConflict("终端控制权或命令已变化。")
        if self.control == "finished":
            if operation in ("clear", "close"):
                return
            raise ConsoleConflict("该轮 Worker 已结束，终端记录只读。")
        if self.ending.is_set():
            raise ConsoleConflict("本轮 Worker 正在结束。")
        if self.changing:
            raise ConsoleConflict("请先等工作区保存或 Git 操作结束。")
        if operation == "takeOver" and self.control == "worker":
            if not self.local or not self.shell.pid or self.ending.is_set():
                raise ConsoleConflict("当前没有可接管的本机 PowerShell。")
            self._transfer("requested", "已请求接管，等待 Worker 完成当前操作。")
        elif operation == "release" and self.control == "requested":
            self._transfer("worker", "已取消接管请求。")
        elif operation == "release" and self.control == "operator":
            if self.state in _BUSY:
                raise ConsoleConflict("请先等手动命令结束，或中断它再交还。")
            self._transfer("worker", "已交还 Worker。")
        elif operation == "interrupt" and self.control == "requested" and self.shell.interruptible:
            return
        elif self.control == "operator" and operation in ("run", "input", "interrupt"):
            if operation == "run" and not self.shell.pid:
                raise ConsoleConflict("原 PowerShell 已退出，请交还控制权。")
            return
        else:
            raise ConsoleConflict("请先接管该 Worker 的终端。")

    def start(self, command):
        super().start(command)
        self.manual_count += 1

    def checkpoint(self, stopped, heartbeat, acquired):
        """Only the executing Worker can grant control, between actions and outside runtime locks."""
        with self.group.changed:
            if self.control != "requested":
                return None
            if self.group.closed or self.ending.is_set() or not self.shell.pid:
                self._transfer("worker", "PowerShell 已退出，未接管。")
                return None
            self.manual_count = 0
            self.workspace_changes = 0
            self._transfer("operator", "Worker 已暂停。现在由你操作这个 PowerShell。")
        acquired()
        while not stopped():
            heartbeat()
            with self.group.changed:
                if self.control != "operator":
                    break
                if self.group.closed and self.state not in _BUSY:
                    self._transfer("worker", "工作区已关闭，已交还 Worker。")
                    break
                self.group.changed.wait(.3)
        return None if stopped() else self.manual_count

    def close(self):
        # The Worker owns the process lifetime even when a project is archived.
        with self.group.changed:
            if self.control == "operator" and self.state in _BUSY and self.shell:
                self.shell.terminate()
            self.group.notify()

    def finish(self):
        with self.group.changed:
            self.ending.set()
            self.group.changed.wait_for(lambda: not self.changing)
            if self.control == "operator" and self.state in _BUSY:
                self.shell.terminate()
                self.group.changed.wait_for(lambda: self.state not in _BUSY, timeout=5)
            self.base = self.cwd
            self.name = self.title
        # Drain the process before publishing the read-only transcript. Pipe readers
        # may need the channel lock while closing.
        self.shell.close()
        with self.group.changed:
            self.shell = None
            self._transfer("finished", "本轮 Worker 已结束，保留终端记录。")
            self.group.prune_terminals()
