"""Host-owned terminal identity and lifecycle, independent of the command backend."""
from __future__ import annotations

import subprocess
from contextlib import suppress
from threading import Event, RLock
from uuid import uuid4

from . import subproc
from .isolation import current, resolve_cwd
from .provider_selection import terminal_binding
from .services import ServiceUnavailable


class TerminalSession:
    """Bind one terminal to one provider generation until the channel is closed."""

    def __init__(self, provider=None, *, stopped=None, bind=None, output=None, environment=None):
        self.provider = provider or terminal_binding()
        self._stopped = stopped
        self._closed = False
        self._interrupted = Event()
        self._output, self._bind = output, bind
        self.terminal = None
        self.label = ""
        self.session_id = uuid4().hex
        self._cwd = None
        self._driver = None
        self._environment = environment
        self._lock = RLock()
        self._detach = None

    def cancelled(self):
        return self._closed or self._interrupted.is_set() or bool(self._stopped and self._stopped())

    @property
    def driver(self):
        with self._lock:
            if self._closed:
                raise ServiceUnavailable("终端或提供此终端的插件已关闭")
            if self._driver is None:
                options = {"stopped":self.cancelled, "output":self._output, "bind":self._bind,
                           "environment":self._environment, "session_id":self.session_id}
                driver = self.provider(options)
                if not callable(getattr(driver, "execute", None)) or not callable(getattr(driver, "close", None)):
                    raise ValueError("终端 Provider 必须提供 execute、close")
                try:
                    self._detach = self.provider.watch(self.close)
                except ServiceUnavailable:
                    driver.close()
                    raise
                self._driver = driver
                if self.terminal is not None and hasattr(driver, "on_attach"):
                    driver.on_attach(self.terminal)
            return self._driver

    @property
    def pid(self):
        return getattr(self._driver, "pid", None)

    @property
    def process(self):
        return getattr(self._driver, "process", None)

    @property
    def cwd(self):
        return getattr(self._driver, "cwd", self._cwd)

    @property
    def environment(self):
        return getattr(self._driver, "environment", self._environment)

    @property
    def interruptible(self):
        return getattr(self._driver, "interruptible", self._driver is not None)

    def attach(self):
        if self._bind and self.terminal is None:
            self.terminal = self._bind(self)
            if self.terminal is not None:
                self._output = self.terminal.receive
                if self._driver is not None and hasattr(self._driver, "on_attach"):
                    self._driver.on_attach(self.terminal)
        return self.terminal

    def run(self, *args, **kwargs):
        """Existing callers supplying a PowerShell prelude keep the same underlying session."""
        return self.driver.run(*args, **kwargs)

    def execute(self, command, work, timeout, defaults):
        self.provider.check()
        self._interrupted.clear()
        if self.cancelled():
            raise subproc.Cancelled()
        timeout = subproc.command_timeout(timeout, current())
        request = {"command":command, "cwd":str(work), "timeout":timeout,
                   "session_id":self.session_id, "defaults":dict(defaults)}
        try:
            result = self.driver.execute(request)
        except InterruptedError as exc:
            raise subproc.Cancelled() from exc
        except TimeoutError as exc:
            raise subprocess.TimeoutExpired(command, timeout) from exc
        if isinstance(result, subprocess.CompletedProcess):
            return result
        if not isinstance(result, dict) or type(result.get("exit_code")) is not int or not all(
                isinstance(result.get(k, ""), str) for k in ("stdout", "stderr", "cwd")):
            raise ValueError("终端返回格式无效")
        location, error = resolve_cwd(result.get("cwd") or str(work))
        if error or location is None or not location.is_dir():
            raise ValueError("终端返回的当前目录不可用")
        self._cwd = location
        code = result["exit_code"]
        stdout, stderr = result.get("stdout", ""), result.get("stderr", "")
        if self._output:
            for name, value in (("stdout",stdout),("stderr",stderr)):
                if value:
                    self._output(name, value)
        if self.terminal:
            self.terminal.exit_code = code
        return subprocess.CompletedProcess(command, code, stdout, stderr)

    def interrupt(self):
        if handle := getattr(self._driver, "interrupt", None):
            handle()
        else:
            self._interrupted.set()

    def stop_child(self, identity):
        if not (handle := getattr(self._driver, "stop_child", None)):
            raise ValueError("此终端没有可管理的本机子进程")
        handle(identity)

    @property
    def can_input(self):
        return callable(getattr(self._driver, "send_input", None))

    def send_input(self, text):
        if not (handle := getattr(self._driver, "send_input", None)):
            raise ValueError("当前终端不支持标准输入")
        handle(text)

    def terminate(self):
        if handle := getattr(self._driver, "terminate", None):
            handle()
        else:
            self._interrupted.set()

    def reset(self):
        """Release a stopped driver without changing the provider of this tab."""
        with self._lock:
            driver, self._driver = self._driver, None
            self._cwd = None
            if self._detach:
                self._detach()
                self._detach = None
            if driver is not None:
                with suppress(OSError, RuntimeError, ValueError):
                    driver.close()

    def close(self):
        with self._lock:
            self._closed = True
            self.reset()
