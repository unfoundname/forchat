"""Start, health-check and release a single loopback HTTP preview."""
from __future__ import annotations

import codecs
import re
import socket
import subprocess
from collections import deque
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException
from io import BufferedReader, TextIOWrapper
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock, Thread
from time import monotonic
from typing import cast

from . import exec as processes
from .env_scrub import clean_environ
from .service_processes import owned_loopback_ports
from .worktree import GitWorktree

LOOPBACK = "127.0.0.1"
STARTUP_SECONDS = 45


def preview_port() -> int:
    with socket.socket() as listener:
        listener.bind((LOOPBACK, 0))
        return listener.getsockname()[1]


def _responding(port: int, path: str) -> bool:
    # Direct loopback HTTP keeps readiness independent of proxies and redirects.
    connection = HTTPConnection(LOOPBACK, port, timeout=0.35)
    try:
        connection.request("GET", path)
        with connection.getresponse() as response:
            return 200 <= response.status < 300
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


@dataclass
class Preview:
    temporary: TemporaryDirectory | None
    worktree: GitWorktree | None
    process: subprocess.Popen
    port: int
    health: str
    started: float = field(default_factory=monotonic)
    lines: deque[str] = field(default_factory=lambda: deque(maxlen=16))
    lock: RLock = field(default_factory=RLock)
    state: str = "starting"
    error: str | None = None
    disposed: bool = False
    discovered: bool = False
    next_discovery: float = 0.0

    @classmethod
    def launch(cls, argv, workspace: Path, port, health, data, *, temporary=None, worktree=None,
               run_job=None, memory_mb=None):
        env = clean_environ({"HOST": LOOPBACK, "PORT": str(port), "DATA_DIR": str(data)})
        from .automation_media import prepare_automated_process
        argv = prepare_automated_process(argv, env)
        process = processes.spawn(argv, cwd=workspace, env=env, run_job=run_job, memory_mb=memory_mb,
                                  own_tree=True, stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        preview = cls(temporary, worktree, process, port, health)
        try:
            Thread(target=preview.read_log, daemon=True).start()
        except BaseException:
            processes.kill_tree(process)
            processes.release(process)
            raise
        return preview

    def read_log(self) -> None:
        if self.process.stdout is None:
            return
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        with cast(TextIOWrapper, self.process.stdout) as stream:
            while chunk := cast(BufferedReader, stream.buffer).read1(4096):
                with self.lock:
                    self.lines.append(decoder.decode(chunk))
            with self.lock:
                self.lines.append(decoder.decode(b"", final=True))

    def close(self, state: str = "stopped", error: str | None = None) -> None:
        if not self.disposed:
            processes.kill_tree(self.process)
            processes.release(self.process)
            self.process.wait(timeout=5)
            if self.worktree is not None:
                self.worktree.remove()
            if self.temporary is not None:
                self.temporary.cleanup()
            self.disposed = True
        self.state, self.error = state, error

    def announced_port(self, log):
        """A project CLI may ignore PORT. Confirm the serving PID before probing the alternative."""
        if self.discovered or monotonic() < self.next_discovery:
            return None
        clean = re.sub(r"\x1b\[[0-9;]*m", "", log)
        choices = {int(p) for p in re.findall(r"http://(?:127\.0\.0\.1|localhost):([0-9]{1,5})(?=/|\s|$)", clean)}
        if not choices or self.port in choices:
            return None
        self.next_discovery = monotonic() + .4
        bound = choices & owned_loopback_ports(self.process, LOOPBACK)
        if len(bound) == 1 and self.process.poll() is None:
            return next(iter(bound))
        return None

    def current(self):
        return (not self.disposed and self.process.poll() is None
                and (not self.discovered or self.port in owned_loopback_ports(self.process, LOOPBACK)))

    def healthy(self) -> bool:
        return self.current() and _responding(self.port, self.health) and self.process.poll() is None

    def describe(self) -> dict:
        if not self.disposed and (exit_code := self.process.poll()) is not None:
            hint = "。命令已结束，未持续监听。请核对项目启动脚本的服务模式和端口参数" if exit_code == 0 else ""
            self.close("failed", f"项目进程已退出（退出码 {exit_code}）{hint}")
        if self.state == "starting":
            if self.healthy():
                self.state = "ready"
            elif monotonic() - self.started > STARTUP_SECONDS:
                self.close("failed", "项目未通过本机健康检查，请查看启动日志")
        with self.lock:
            log = "".join(self.lines)[-8000:]
        return {"status": self.state, "url": f"http://{LOOPBACK}:{self.port}/" if self.state == "ready" else None,
                "log": log, "error": self.error}
