"""Windows executable image lookup shared by installed checks and window capture."""
import ctypes
from ctypes import wintypes
import sys


if sys.platform == "win32":
    _kernel32 = ctypes.windll.kernel32
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    )
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)


def windows_process_image(pid: int) -> str:
    """Return the Win32 image path, or an empty string when it is unavailable."""
    if sys.platform != "win32" or type(pid) is not int or not 0 < pid < 2 ** 32:
        return ""
    handle = _kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(32768)
        image = ctypes.create_unicode_buffer(size.value)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
            return image.value
    finally:
        _kernel32.CloseHandle(handle)
    return ""
