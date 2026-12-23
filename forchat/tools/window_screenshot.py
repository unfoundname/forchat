"""window_screenshot：直接截一个应用窗口（Win32 PrintWindow，不需要浏览器）。

用途：截我们自己的软件 / 任何桌面窗口（聊天客户端、编辑器、终端）；
后台窗口也能截，不要求它在前台。失败时回退到"前台 + 屏幕区域"。

返回 `@@IMAGE:<path>@@` 标记；运行时在 FORCHAT_VISION=1 时转成多模态消息。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import os
from pathlib import Path
import sys
import time

from ..registry import tool
from ..windows_process_image import windows_process_image
from ._images import image_output, image_result

WINDOWS = sys.platform == "win32"
PW_RENDERFULLCONTENT = 0x2


def _enable_dpi_awareness() -> None:
    """必须在取窗口坐标前开启，否则 GetWindowRect 给的是缩放后的逻辑尺寸，
    PrintWindow 会把窗口右侧/底部裁掉（高 DPI 下常见）。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # per-monitor v2
    except Exception:                                  # noqa: BLE001
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:                              # noqa: BLE001
            pass


if WINDOWS:
    _enable_dpi_awareness()
    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32
    _WNDENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    _user32.GetWindowThreadProcessId.argtypes = (w.HWND, ctypes.POINTER(w.DWORD))
    _user32.GetForegroundWindow.restype = w.HWND


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG),
        ("biPlanes", w.WORD), ("biBitCount", w.WORD), ("biCompression", w.DWORD),
        ("biSizeImage", w.DWORD), ("biXPelsPerMeter", w.LONG),
        ("biYPelsPerMeter", w.LONG), ("biClrUsed", w.DWORD), ("biClrImportant", w.DWORD),
    ]


class _BitmapInfo(ctypes.Structure):
    _fields_ = [("bmiHeader", _BitmapInfoHeader), ("bmiColors", w.DWORD * 3)]


def _windows() -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []

    def callback(hwnd, _):
        if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
            return True
        length = _user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        found.append((hwnd, buf.value))
        return True

    _user32.EnumWindows(_WNDENUMPROC(callback), 0)
    return found


def _capture(hwnd: int):
    from PIL import Image

    rect = w.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    hdc = _user32.GetWindowDC(hwnd)
    mem = _gdi32.CreateCompatibleDC(hdc)
    bmp = _gdi32.CreateCompatibleBitmap(hdc, width, height)
    _gdi32.SelectObject(mem, bmp)
    ok = _user32.PrintWindow(hwnd, mem, PW_RENDERFULLCONTENT)
    bmi = _BitmapInfo()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BitmapInfoHeader)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = -height
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    buf = ctypes.create_string_buffer(width * height * 4)
    _gdi32.GetDIBits(mem, bmp, 0, height, buf, ctypes.byref(bmi), 0)
    image = Image.frombuffer("RGBA", (width, height), buf, "raw", "BGRA", 0, 1)
    _gdi32.DeleteObject(bmp)
    _gdi32.DeleteDC(mem)
    _user32.ReleaseDC(hwnd, hdc)
    return ok, image.convert("RGB"), rect


def _window_owner(hwnd: int) -> tuple[int, str]:
    pid = w.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value, windows_process_image(pid.value)


def _fallback_grab(hwnd: int):
    from PIL import ImageGrab

    _user32.SetForegroundWindow(hwnd)
    time.sleep(0.2)
    if _user32.GetForegroundWindow() != hwnd:
        return None
    rect = w.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    image = ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom))
    return image if _user32.GetForegroundWindow() == hwnd else None


@tool(
    description="截取一个桌面应用窗口（Win32 PrintWindow，无需浏览器；后台窗口也可以）。"
                "按标题及可选的进程身份核对唯一窗口。验收时传入候选 PID 或可执行文件绝对路径。",
    params={
        "title": "窗口标题的子串（不区分大小写），例如 'DeepSeek Harness'",
        "pid": "候选主窗口所属进程的 PID",
        "executable": "候选主窗口所属进程的可执行文件绝对路径",
    },
)
def window_screenshot(title: str = "", pid: int = 0, executable: str = "") -> str:
    if not WINDOWS:
        return "错误：窗口截图只支持 Windows"
    title = (title or "").strip().lower()
    if not title:
        return "错误：window_screenshot 需要 title（窗口标题的一部分）"
    if type(pid) is not int or pid < 0 or not isinstance(executable, str):
        return "错误：pid 须为正整数，executable 须为绝对路径"
    if executable and not Path(executable).is_absolute():
        return "错误：executable 须为候选程序的绝对路径"
    matches = []
    host_pid = os.environ.get("FORCHAT_DESKTOP_HOST_PID")
    host_match = False
    for hwnd, name in _windows():
        if title not in name.lower():
            continue
        actual_pid, actual_path = _window_owner(hwnd)
        if str(actual_pid) == host_pid:
            host_match = True
            continue
        if not actual_pid or (pid and pid != actual_pid):
            continue
        if executable and (not actual_path or Path(executable).resolve() != Path(actual_path).resolve()):
            continue
        matches.append((hwnd, name, actual_pid, actual_path))
    if host_match and not (pid or executable):
        return "错误：该标题匹配 ForChat 宿主。请核对候选程序是否已启动，并指定候选 PID 或可执行文件绝对路径"
    if not matches:
        return f"错误：没有找到标题包含「{title}」且符合进程条件的可见候选窗口"
    if len(matches) != 1:
        return f"错误：匹配到 {len(matches)} 个候选窗口，请指定 PID 及更精确的标题"
    hwnd, name, actual_pid, actual_path = matches[0]
    ok, image, _ = _capture(hwnd)
    if not ok or image.getextrema() == ((0, 0), (0, 0), (0, 0)):
        if _window_owner(hwnd) != (actual_pid, actual_path):
            return "错误：窗口所属进程已改变，截图未保存"
        image = _fallback_grab(hwnd)
    if image is None or _window_owner(hwnd) != (actual_pid, actual_path):
        return "错误：无法确认截图来自指定候选窗口，请核对窗口是否可见及其进程身份"
    try:
        out = image_output("window")
        image.save(out)
    except (OSError, ValueError) as exc:
        return f"错误：保存窗口截图失败：{exc}"
    return f"窗口「{name}」已截取 PID={actual_pid} executable={actual_path or '未取得'} {image_result(out)}"
