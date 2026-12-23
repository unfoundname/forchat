"""Attended assistance. Windows owns the screen, user prompts and all keyboard/mouse input."""

from __future__ import annotations

import os
import platform
import re
from contextlib import suppress
from pathlib import Path
from subprocess import DEVNULL, TimeoutExpired
from threading import Event, Lock, RLock, Thread
from time import monotonic
from uuid import uuid4

from . import exec as processes
from .project_deploy_transport import VERSION_ID, valid_host

POLL_SECONDS = 3
_ACTIVE = {"pending", "approved", "window"}
_TERMINAL = {"expired", "declined", "ended", "failed"}


def session_number():
    if os.name == "nt":
        import ctypes

        number = ctypes.c_ulong()
        if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(number)) and number.value:
            return number.value
    raise ValueError("请在接收方的 Windows 桌面会话里打开 ForChat。")


def desktop_program():
    if os.name == "nt":
        path = Path(os.environ["SystemRoot"]) / "System32" / "mstsc.exe"
        if path.is_file():
            return str(path)
    raise ValueError("本机没有 Windows 远程桌面客户端。")


def desktop_arguments(host, session, mode):
    if (
        not valid_host(host)
        or type(session) is not int
        or not 0 < session < 2**32
        or mode not in ("view", "control")
    ):
        raise ValueError("无效的桌面会话。")
    return [f"/v:{host}", f"/shadow:{session}", "/prompt", "/public"] + (
        ["/control"] if mode == "control" else []
    )


def launch(host, session, mode):
    return processes.spawn(
        [desktop_program(), *desktop_arguments(host, session, mode)],
        scrub=True,
        stdin=DEVNULL,
        stdout=DEVNULL,
        stderr=DEVNULL,
        own_tree=True,
    )


class DesktopConsent:
    """The receiving user authorizes a single invitation and its exact access mode."""

    def __init__(self):
        session_number()
        self._lock = RLock()
        self._current = None
        self._deadline = 0

    def state(self):
        with self._lock:
            if not self._current:
                return {"status": "available"}
            if self._current["status"] in _ACTIVE and monotonic() >= self._deadline:
                self._current["status"] = "expired"
            return self._current.copy()

    def decide(self, invitation, decision):
        with self._lock:
            current = self.state()
            if not self._current or invitation != current["invitation"]:
                raise ValueError("该桌面请求已失效。")
            if decision in ("allow", "decline") and current["status"] == "pending":
                self._current["status"] = "approved" if decision == "allow" else "declined"
                self._deadline = monotonic() + 45
            elif decision == "end" and current["status"] in _ACTIVE:
                self._current["status"] = "ended"
            else:
                raise ValueError("桌面请求已处理或已到期。")
            return self.state()

    def handle(self, request):
        fields = {"invitation", "mode", "projectId", "device"}
        if (
            set(request) != fields | {"action", "operation"}
            or request["action"] != "desktop"
            or any(not isinstance(request[k], str) for k in fields)
            or not re.fullmatch("[a-f0-9]{32}", request["invitation"])
            or request["mode"] not in ("view", "control")
            or not VERSION_ID.fullmatch(request["projectId"])
            or not request["device"].isprintable()
            or not 1 <= len(request["device"]) <= 128
        ):
            raise ValueError("桌面请求格式无效。")
        with self._lock:
            current = self.state()
            operation = request["operation"]
            if operation == "request":
                if current["status"] in _ACTIVE or current.get("invitation") == request["invitation"]:
                    raise ValueError("已有协助请求或邀请已过期，请结束后重试。")
                self._current = {**{k: request[k] for k in fields}, "status": "pending"}
                self._deadline = monotonic() + 90
            elif any(current.get(k) != request[k] for k in fields):
                raise ValueError("桌面请求与当前授权不匹配。")
            elif operation == "open" and current["status"] == "approved":
                session = session_number()
                self._current["status"] = "window"
                self._deadline = monotonic() + 20
                return {"status": "window", "session": session}
            elif operation == "end":
                self._current["status"] = "ended"
            elif operation == "check":
                if current["status"] == "window":
                    self._deadline = monotonic() + 20
            else:
                raise ValueError("接收方尚未同意，或此邀请已使用。")
            return {"status": self._current["status"]}


class DesktopClient:
    """One Windows client per invitation. Closing the project link closes this window."""

    def __init__(self, host, project_id, send):
        self.host = host
        self._send = send
        self._request = {
            "action": "desktop",
            "invitation": uuid4().hex,
            "projectId": project_id,
            "device": (platform.node() or "Windows")[:128],
        }
        self._lock = RLock()
        self._io = Lock()
        self._ended = Event()
        self._status = "idle"
        self._process = None
        self._error = None

    def state(self):
        with self._lock:
            return {
                "status": self._status,
                "mode": self._request.get("mode"),
                "error": self._error,
                "invitation": self._request["invitation"],
            }

    def _call(self, operation):
        return self._send({**self._request, "operation": operation})

    def request(self, mode):
        if mode not in ("view", "control"):
            raise ValueError("请选择仅查看或允许操作。")
        desktop_program()
        with self._io:
            with self._lock:
                if self._status != "idle":
                    raise ValueError("请勿重复请求。")
                self._request["mode"] = mode
            if self._call("request").get("status") != "pending":
                raise ValueError("对方未收到协助请求。")
            with self._lock:
                if not self._ended.is_set():
                    self._status = "pending"
            Thread(target=self._watch, daemon=True).start()

    def open(self):
        with self._io:
            with self._lock:
                if self._status != "approved":
                    raise ValueError("需要对方先同意本次请求。")
            try:
                reply = self._call("open")
                with self._lock:
                    if reply.get("status") != "window" or self._ended.is_set():
                        raise ValueError("桌面授权已失效。")
                    self._process = launch(self.host, reply.get("session"), self._request["mode"])
                    self._status = "window"
            except (ValueError, RuntimeError, OSError):
                self._finish("failed", "无法打开桌面，请核对授权和 Windows 远程桌面客户端。")
                raise

    def _finish(self, status, error=None):
        with self._lock:
            self._ended.set()
            if self._process:
                proc, self._process = self._process, None
                with suppress(OSError, TimeoutExpired):
                    if proc.poll() is None:
                        processes.kill_tree(proc)
                    proc.wait(timeout=3)
                processes.release(proc)
            self._status, self._error = status, error

    def close(self):
        self._finish("ended")

    def _watch(self):
        try:
            while not self._ended.wait(POLL_SECONDS):
                with self._io:
                    with self._lock:
                        if self._ended.is_set():
                            break
                        if self._process and (exit_code := self._process.poll()) is not None:
                            if exit_code:
                                self._finish(
                                    "failed", f"远程桌面窗口已退出（{exit_code}），请核对会话权限和网络。"
                                )
                            else:
                                self._finish("ended")
                            break
                    status = self._call("check").get("status")
                    with self._lock:
                        if self._ended.is_set():
                            break
                        if status in _TERMINAL:
                            self._finish(status)
                            return
                        if status not in _ACTIVE or (status == "window") != bool(self._process):
                            raise ValueError("桌面授权已变化。")
                        self._status = status
        except (ValueError, OSError, RuntimeError):
            self._finish("failed", "与接收端的连接中断，已结束本次协助。")
            return
        with suppress(ValueError, OSError, RuntimeError):
            self._call("end")
