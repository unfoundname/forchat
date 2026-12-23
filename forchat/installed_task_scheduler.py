"""Use a pre-registered, on-demand Windows task for the interactive Sandbox desktop."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import os
import re
from pathlib import Path, PureWindowsPath
from subprocess import DEVNULL, PIPE, TimeoutExpired, list2cmdline
from sys import platform
from xml.etree.ElementTree import Element, ParseError, SubElement, fromstring, tostring

from . import exec as processes
from .installed_guest import isolated_python_command
from .secrets_runtime import redact_secrets
from .subproc import SandboxUnavailable


_NAMESPACE = "http://schemas.microsoft.com/windows/2004/02/mit/task"
_NS = {"t": _NAMESPACE}
_SID = re.compile(r"S-1-[0-9]+(?:-[0-9]+){1,14}")
_TASK = re.compile(r"\\[A-Za-z0-9][A-Za-z0-9 _.-]*(?:\\[A-Za-z0-9][A-Za-z0-9 _.-]*)*")
_NARROW_UTF16_DECLARATION = re.compile(br"""<\?xml\b[^?]*\bencoding=(?:"UTF-16"|'UTF-16')[^?]*\?>""", re.I)


def _active_session(session_id):
    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    query, release = wts.WTSQuerySessionInformationW, wts.WTSFreeMemory
    query.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
                      ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
    query.restype = wintypes.BOOL
    release.argtypes = [ctypes.c_void_p]
    release.restype = None
    data, size = ctypes.c_void_p(), wintypes.DWORD()
    # WTSConnectState (8) returns a WTS_CONNECTSTATE_CLASS; WTSActive is 0.
    if not query(None, session_id, 8, ctypes.byref(data), ctypes.byref(size)):
        return False
    try:
        return bool(data and size.value == ctypes.sizeof(ctypes.c_int)
                    and ctypes.cast(data, ctypes.POINTER(ctypes.c_int)).contents.value == 0)
    finally:
        release(data)


def _ordinary_input_desktop():
    user = ctypes.WinDLL("user32", use_last_error=True)
    open_desktop, info, close = user.OpenInputDesktop, user.GetUserObjectInformationW, user.CloseDesktop
    open_desktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_desktop.restype = wintypes.HANDLE
    info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                     wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    info.restype = wintypes.BOOL
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    desktop = open_desktop(0, False, 1)  # DESKTOP_READOBJECTS
    if not desktop:
        return False
    try:
        name, size = ctypes.create_unicode_buffer(256), wintypes.DWORD()
        return bool(info(desktop, 2, name, ctypes.sizeof(name), ctypes.byref(size))
                    and name.value.casefold() == "default")  # UOI_NAME
    finally:
        close(desktop)


def require_interactive_process():
    if platform != "win32":
        raise SandboxUnavailable("独立 Windows 来宾需要 Windows 交互会话")
    query = ctypes.WinDLL("kernel32", use_last_error=True).ProcessIdToSessionId
    query.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    query.restype = wintypes.BOOL
    session = wintypes.DWORD()
    if not query(os.getpid(), ctypes.byref(session)) or session.value == 0:
        raise SandboxUnavailable("当前进程位于 Session 0；请使用已登记的交互桌面按需任务")
    if not _active_session(session.value) or not _ordinary_input_desktop():
        raise SandboxUnavailable("Windows 桌面验收需要已登录、已连接且未锁定的交互桌面")
    return session.value


def _worker_command(runtime, queue_root, wsb, timeout):
    if (any(not path.is_absolute() for path in (runtime, queue_root, wsb))
            or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError("Windows 桌面验收任务须使用绝对路径和有限的等待时间")
    return isolated_python_command(
        runtime, "forchat.installed_controller", "--desktop-once", "--desktop-queue", queue_root,
        "--runtime", runtime, "--wsb", wsb, "--timeout", str(float(timeout)), windowless=True,
    )


def desktop_task_xml(runtime, queue_root, wsb, timeout, sid):
    """Prepare a local task definition. The operator registers it separately."""
    if not isinstance(sid, str) or not _SID.fullmatch(sid):
        raise ValueError("Windows 桌面验收任务缺少用户 SID")
    command = _worker_command(runtime, queue_root, wsb, timeout)
    task = Element("Task", xmlns=_NAMESPACE, version="1.4")
    SubElement(task, "Triggers")
    principal = SubElement(SubElement(task, "Principals"), "Principal", id="DesktopReviewer")
    SubElement(principal, "UserId").text = sid
    SubElement(principal, "LogonType").text = "InteractiveToken"
    SubElement(principal, "RunLevel").text = "LeastPrivilege"
    settings = SubElement(task, "Settings")
    for name, value in (
        ("MultipleInstancesPolicy", "IgnoreNew"), ("AllowStartOnDemand", "true"),
        ("DisallowStartIfOnBatteries", "false"), ("StopIfGoingOnBatteries", "false"),
        ("StartWhenAvailable", "false"), ("WakeToRun", "false"), ("RunOnlyIfIdle", "false"),
        ("ExecutionTimeLimit", f"PT{math.ceil(timeout) + 90}S"),
    ):
        SubElement(settings, name).text = value
    action = SubElement(SubElement(task, "Actions", Context="DesktopReviewer"), "Exec")
    SubElement(action, "Command").text = command[0]
    SubElement(action, "Arguments").text = list2cmdline(command[1:])
    SubElement(action, "WorkingDirectory").text = str(runtime)
    return tostring(task, encoding="unicode")


def _validate_task(xml, runtime, queue_root, wsb, timeout, sid):
    if len(xml) > 64 * 1024:
        raise SandboxUnavailable("Windows 桌面验收任务定义超过上限")
    try:
        root = fromstring(xml)
    except (ParseError, ValueError) as exc:
        # Some schtasks builds emit narrow redirected output with a UTF-16 XML declaration.
        declaration = _NARROW_UTF16_DECLARATION.match(xml)
        if declaration is None:
            raise SandboxUnavailable("Windows 桌面验收任务定义不可读") from exc
        body = xml[declaration.end():]
        try:
            try:
                decoded = body.decode("utf-8")
            except UnicodeDecodeError:
                if platform != "win32":
                    raise
                decoded = body.decode("oem")
            root = fromstring(decoded)
        except (ParseError, ValueError) as narrowed:
            raise SandboxUnavailable("Windows 桌面验收任务定义不可读") from narrowed
    if root.tag != f"{{{_NAMESPACE}}}Task":
        raise SandboxUnavailable("验收任务定义无法核对")
    command = _worker_command(runtime, queue_root, wsb, timeout)
    principals = root.findall("t:Principals/t:Principal", _NS)
    actions = root.find("t:Actions", _NS)
    triggers = root.find("t:Triggers", _NS)
    settings = root.find("t:Settings", _NS)
    if (len(principals) != 1 or actions is None or len(actions) != 1
            or actions[0].tag != f"{{{_NAMESPACE}}}Exec"
            or (triggers is not None and len(triggers)) or settings is None):
        raise SandboxUnavailable("Windows 桌面验收任务必须只有一个固定按需动作")
    principal, action = principals[0], actions[0]
    if (principal.findtext("t:UserId", namespaces=_NS) != sid
            or principal.findtext("t:LogonType", namespaces=_NS) != "InteractiveToken"
            or principal.findtext("t:RunLevel", "LeastPrivilege", _NS) != "LeastPrivilege"
            or (actions.get("Context") and actions.get("Context") != principal.get("id"))
            or settings.findtext("t:Enabled", "true", _NS) != "true"
            or settings.findtext("t:AllowStartOnDemand", "true", _NS) != "true"
            or settings.findtext("t:MultipleInstancesPolicy", "IgnoreNew", _NS) != "IgnoreNew"
            or settings.findtext("t:StartWhenAvailable", "false", _NS) != "false"
            or settings.findtext("t:WakeToRun", "false", _NS) != "false"
            or settings.find("t:RestartOnFailure", _NS) is not None
            or PureWindowsPath(action.findtext("t:Command", "", _NS)) != PureWindowsPath(command[0])
            or action.findtext("t:Arguments", "", _NS) != list2cmdline(command[1:])
            or PureWindowsPath(action.findtext("t:WorkingDirectory", "", _NS)) != PureWindowsPath(runtime)):
        raise SandboxUnavailable("Windows 桌面验收任务的用户、会话权限或固定动作与登记不一致")


def _system_tool(name, *arguments):
    if platform != "win32":
        raise SandboxUnavailable("需要 Windows 本机的任务计划程序")
    binary = Path(os.environ["SystemRoot"]) / "System32" / name
    proc = processes.spawn([str(binary), *arguments], scrub=True, stdin=DEVNULL, stdout=PIPE, stderr=PIPE,
                           text=False, encoding=None, errors=None)
    try:
        data, errors = proc.communicate(timeout=12)
    except TimeoutExpired:
        processes.kill_tree(proc)
        proc.communicate()
        raise SandboxUnavailable("Windows 桌面验收任务检查超时") from None
    finally:
        processes.release(proc)
    if proc.returncode != 0:
        diagnostic = redact_secrets(errors[:600].decode("utf-8", errors="replace").strip())
        raise SandboxUnavailable(f"Windows 桌面验收任务不可用。{diagnostic}")
    return data


def current_windows_sid():
    output = _system_tool("whoami.exe", "/user", "/fo", "csv", "/nh")
    encoding = "utf-16-le" if b"\0" in output[:16] else "utf-8"
    matches = _SID.findall(output.decode(encoding, errors="replace"))
    if len(matches) != 1:
        raise SandboxUnavailable("无法核对 Windows 桌面验收任务的登录身份")
    return matches[0]


def start_registered_desktop_task(name, runtime, queue_root, wsb, timeout):
    if not isinstance(name, str) or len(name) > 240 or not _TASK.fullmatch(name):
        raise ValueError("Windows 桌面验收任务须使用已登记的绝对任务名")
    if not (runtime / "pythonw.exe").is_file():
        raise SandboxUnavailable("缺少已部署的无控制台桌面验收程序 pythonw.exe")
    before = _system_tool("schtasks.exe", "/Query", "/TN", name, "/XML")
    _validate_task(before, runtime, queue_root, wsb, timeout, current_windows_sid())
    _system_tool("schtasks.exe", "/Run", "/TN", name)
