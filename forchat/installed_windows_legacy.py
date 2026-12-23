"""Measure one disposable Windows Sandbox launched by the inbox .wsb client."""
from __future__ import annotations

import ctypes as ct
import math
import os
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as w
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from subprocess import DEVNULL
from sys import platform
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

from . import exec as processes
from .atomic_file import read_regular_file, write_atomic_text
from .installed_guest import guest_diagnostic_stage, guest_timeout_detail
from .subproc import SandboxUnavailable
from .windows_process_image import windows_process_image


_LAUNCHER = "WindowsSandbox.exe"
_CLIENT = "WindowsSandboxClient.exe"
_STOP_SECONDS = 30
_MEASUREMENT_LIMIT = 8 * 1024 * 1024
_WM_CLOSE = 0x0010
_WM_COMMAND = 0x0111
_WM_GETTEXT = 0x000D
_IDOK, _IDCANCEL = 1, 2
_GW_OWNER = 4


class _ProcessEntry(ct.Structure):
    _fields_ = [
        ("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD),
        ("heap", ct.c_size_t), ("module", w.DWORD), ("threads", w.DWORD),
        ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD),
        ("name", w.WCHAR * 260),
    ]


if platform == "win32":
    _kernel = ct.WinDLL("kernel32", use_last_error=True)
    _user = ct.WinDLL("user32", use_last_error=True)
    _WindowCallback = ct.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    for library, definitions in (
        (_kernel, (
            ("CreateToolhelp32Snapshot", (w.DWORD, w.DWORD), w.HANDLE),
            ("Process32FirstW", (w.HANDLE, ct.POINTER(_ProcessEntry)), w.BOOL),
            ("Process32NextW", (w.HANDLE, ct.POINTER(_ProcessEntry)), w.BOOL),
            ("OpenProcess", (w.DWORD, w.BOOL, w.DWORD), w.HANDLE),
            ("GetProcessTimes", (w.HANDLE, *([ct.POINTER(w.FILETIME)] * 4)), w.BOOL),
            ("WaitForSingleObject", (w.HANDLE, w.DWORD), w.DWORD),
            ("CloseHandle", (w.HANDLE,), w.BOOL),
        )),
        (_user, (
            ("EnumWindows", (_WindowCallback, w.LPARAM), w.BOOL),
            ("EnumChildWindows", (w.HWND, _WindowCallback, w.LPARAM), w.BOOL),
            ("GetWindowThreadProcessId", (w.HWND, ct.POINTER(w.DWORD)), w.DWORD),
            ("IsWindowVisible", (w.HWND,), w.BOOL),
            ("IsWindowEnabled", (w.HWND,), w.BOOL),
            ("GetWindow", (w.HWND, w.UINT), w.HWND),
            ("GetClassNameW", (w.HWND, w.LPWSTR, ct.c_int), ct.c_int),
            ("GetParent", (w.HWND,), w.HWND),
            ("GetDlgItem", (w.HWND, ct.c_int), w.HWND),
            ("GetDlgCtrlID", (w.HWND,), ct.c_int),
            ("PostMessageW", (w.HWND, w.UINT, w.WPARAM, w.LPARAM), w.BOOL),
            ("SendMessageTimeoutW", (w.HWND, w.UINT, w.WPARAM, w.LPARAM, w.UINT,
                                     w.UINT, ct.POINTER(ct.c_size_t)), ct.c_ssize_t),
        )),
    ):
        for name, arguments, returns in definitions:
            api = getattr(library, name)
            api.argtypes, api.restype = arguments, returns


@dataclass(frozen=True)
class _ProcessRef:
    pid: int
    creation: int
    handle: int


def _members():
    snapshot = _kernel.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == w.HANDLE(-1).value:
        raise ct.WinError(ct.get_last_error())
    entry = _ProcessEntry(size=ct.sizeof(_ProcessEntry))
    result = {}
    try:
        next_entry = _kernel.Process32FirstW
        while next_entry(snapshot, ct.byref(entry)):
            name = entry.name.casefold()
            if name.startswith("windowssandbox"):
                result[entry.pid] = (entry.parent, name)
            next_entry = _kernel.Process32NextW
        if (error := ct.get_last_error()) != 18:  # ERROR_NO_MORE_FILES
            raise ct.WinError(error)
    finally:
        _kernel.CloseHandle(snapshot)
    return result


@contextmanager
def _owned(pid, expected):
    handle = _kernel.OpenProcess(0x101000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
    if not handle:
        raise ct.WinError(ct.get_last_error())
    try:
        times = [w.FILETIME() for _ in range(4)]
        if not _kernel.GetProcessTimes(handle, *(ct.byref(value) for value in times)):
            raise ct.WinError(ct.get_last_error())
        # Keeping this handle open keeps this process ID from being recycled.
        image = windows_process_image(pid)
        if not image or Path(image) != expected:
            raise SandboxUnavailable("旧版 Windows 沙盒进程映像与本次启动不符")
        created = times[0]
        yield _ProcessRef(pid, (created.dwHighDateTime << 32) | created.dwLowDateTime, handle)
    finally:
        _kernel.CloseHandle(handle)


def _alive(process):
    state = _kernel.WaitForSingleObject(process.handle, 0)
    if state == 258:
        return True
    if state == 0:
        return False
    raise ct.WinError(ct.get_last_error())


def _pid(hwnd):
    pid = w.DWORD()
    _user.GetWindowThreadProcessId(hwnd, ct.byref(pid))
    return pid.value


def _window_string(api, hwnd):
    buffer = ct.create_unicode_buffer(1024)
    return buffer.value if api(hwnd, buffer, len(buffer)) else ""


def _control_text(hwnd):
    buffer = ct.create_unicode_buffer(1024)
    received = ct.c_size_t()
    delivered = _user.SendMessageTimeoutW(
        hwnd, _WM_GETTEXT, len(buffer), ct.addressof(buffer), 0x22, 1000, ct.byref(received),
    )
    return buffer.value if delivered else ""


def _windows(client):
    result = {}

    def visit(hwnd, _):
        if _pid(hwnd) == client.pid and _user.IsWindowVisible(hwnd):
            result[hwnd] = (_user.GetWindow(hwnd, _GW_OWNER), _window_string(_user.GetClassNameW, hwnd))
        return True

    if not _user.EnumWindows(_WindowCallback(visit), 0):
        raise ct.WinError(ct.get_last_error())
    return result


def _request_close(client, hwnd):
    if not _alive(client) or _pid(hwnd) != client.pid or not _user.PostMessageW(hwnd, _WM_CLOSE, 0, 0):
        raise SandboxUnavailable("无法请求关闭本轮拥有的旧版 Windows 沙盒窗口")


def _discard_message(text):
    text = " ".join(text.casefold().split())
    return (
        ("close windows sandbox" in text and "discard" in text and "permanently lost" in text)
        or (
            ("关闭 windows 沙盒" in text or "关闭 windows sandbox" in text)
            and "放弃" in text and "永久丢失" in text
        )
    )


def _confirm_discard(client, dialog):
    if not _alive(client) or _pid(dialog) != client.pid or not _user.IsWindowEnabled(dialog):
        return False
    buttons = [_user.GetDlgItem(dialog, item) for item in (_IDOK, _IDCANCEL)]
    for index, button, labels in zip((_IDOK, _IDCANCEL), buttons, ({"ok", "确定"}, {"cancel", "取消"})):
        if (not button or _pid(button) != client.pid or _user.GetParent(button) != dialog
                or _user.GetDlgCtrlID(button) != index or not _user.IsWindowEnabled(button)
                or _window_string(_user.GetClassNameW, button).casefold() != "button"
                or _control_text(button).replace("&", "").strip().casefold() not in labels):
            return False
    if not _user.IsWindowVisible(dialog):
        return False
    texts = []

    def visit(hwnd, _):
        if _pid(hwnd) == client.pid and _window_string(_user.GetClassNameW, hwnd).casefold() == "static":
            texts.append(_control_text(hwnd))
        return True

    _user.EnumChildWindows(dialog, _WindowCallback(visit), 0)
    if not _discard_message(" ".join(texts)):
        return False
    if _pid(dialog) != client.pid or _pid(buttons[0]) != client.pid or _user.GetParent(buttons[0]) != dialog:
        return False
    if not _user.PostMessageW(dialog, _WM_COMMAND, _IDOK, buttons[0]):
        raise SandboxUnavailable("无法确认本轮旧版 Windows 沙盒的丢弃提示")
    return True


def _wait_for_child(launcher, process, deadline):
    while monotonic() < deadline:
        members = _members()
        children = [pid for pid, (parent, name) in members.items()
                    if parent == launcher.pid and name == _CLIENT.casefold()]
        if len(children) == 1 and set(members) <= {launcher.pid, children[0]}:
            return children[0]
        if set(members) - {launcher.pid}:
            raise SandboxUnavailable("旧版 Windows 沙盒进程归属不唯一")
        if process.poll() not in (None, 0):
            raise SandboxUnavailable("系统旧版 Windows 沙盒启动失败")
        sleep(.1)
    raise SandboxUnavailable("没有找到本轮启动的旧版 Windows 沙盒子进程")


def _measurement_digest(path):
    if path.resolve(strict=True) != path:
        raise SandboxUnavailable("旧版 Windows 沙盒测量路径经过链接")
    body = read_regular_file(path, _MEASUREMENT_LIMIT)
    if not body:
        raise SandboxUnavailable("旧版 Windows 沙盒未写入有效测量文件")
    return sha256(body).hexdigest()


def _wait_for_measurement(client, path, deadline, *, identity=None):
    stage = None
    next_diagnostic_check = 0.0
    while (now := monotonic()) < deadline:
        if not _alive(client):
            raise SandboxUnavailable("本轮旧版 Windows 沙盒在测量前退出")
        if now >= next_diagnostic_check:
            stage = guest_diagnostic_stage(path.parent, identity) or stage
            next_diagnostic_check = now + 1
        if os.path.lexists(path):
            return _measurement_digest(path)
        sleep(.15)
    raise SandboxUnavailable("旧版 Windows 沙盒测量超时" + guest_timeout_detail(stage, identity))


def _close_owned(launcher, client):
    deadline = monotonic() + _STOP_SECONDS
    before = _windows(client) if _alive(client) else {}
    main = [hwnd for hwnd, (owner, kind) in before.items() if not owner and kind != "#32770"]
    if len(main) != 1:
        raise SandboxUnavailable("无法唯一确认本轮旧版 Windows 沙盒主窗口")
    _request_close(client, main[0])
    confirmed = False
    while monotonic() < deadline:
        if not _alive(client):
            if not _alive(launcher) and not _members():
                return
        elif not confirmed:
            dialogs = [hwnd for hwnd, (owner, kind) in _windows(client).items()
                       if hwnd not in before and (not owner or owner == main[0]) and kind == "#32770"]
            if len(dialogs) == 1:
                confirmed = _confirm_discard(client, dialogs[0])
        sleep(.15)
    raise SandboxUnavailable("旧版 Windows 沙盒未确认本轮窗口和进程完全退出")


def check_legacy_idle(executable: Path):
    if platform != "win32" or not executable.is_absolute() or executable.name.casefold() != _LAUNCHER.casefold():
        raise SandboxUnavailable("需要宿主验证的系统 Windows Sandbox 启动程序")
    if not executable.is_file() or _members():
        raise SandboxUnavailable("系统旧版 Windows Sandbox 未就绪或已有人使用")


def run_legacy_windows_sandbox(executable: Path, config: str, measurement: Path, *, timeout: float,
                               identity=None) -> str:
    """Launch the trusted .wsb and return a controller ID only after cooperative cleanup."""
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("旧版 Windows 沙盒等待时间须为有限正数")
    if (not measurement.is_absolute() or measurement.resolve() != measurement
            or measurement.name != "measurement.json" or os.path.lexists(measurement)):
        raise SandboxUnavailable("旧版 Windows 沙盒需要本轮独立的测量路径")
    check_legacy_idle(executable)
    deadline = monotonic() + timeout
    guest_id = str(uuid4())
    with TemporaryDirectory(prefix=".forchat-legacy-wsb-") as directory, ExitStack() as handles:
        path = Path(directory) / "case.wsb"
        write_atomic_text(path, config)
        check_legacy_idle(executable)
        process = processes.spawn([str(executable), str(path)], cwd=executable.parent, scrub=True,
                                  stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL)
        handles.callback(processes.release, process)
        launcher = handles.enter_context(_owned(process.pid, executable))
        pid = _wait_for_child(launcher, process, deadline)
        client = handles.enter_context(_owned(pid, executable.with_name(_CLIENT)))
        if client.creation < launcher.creation or _members().get(pid) != (launcher.pid, _CLIENT.casefold()):
            raise SandboxUnavailable("无法证明旧版 Windows 沙盒子进程由本轮启动")
        try:
            digest = _wait_for_measurement(client, measurement, deadline, identity=identity)
        finally:
            try:
                _close_owned(launcher, client)
            except (SandboxUnavailable, OSError) as exc:
                raise SandboxUnavailable(f"旧版 Windows 沙盒 {guest_id} 清理未确认：{exc}") from exc
        if _measurement_digest(measurement) != digest:
            raise SandboxUnavailable("旧版 Windows 沙盒测量在关闭期间发生变化")
    return guest_id
