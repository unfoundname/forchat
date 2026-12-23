"""A temporary workspace root for Windows tools that enumerate every ancestor.

The launcher holds a kernel handle until its child exits. Temporary NT objects
also disappear if the launcher is killed. Never replace a user's DOS device.
"""
import ctypes
import ctypes.wintypes as w
import os
from contextlib import contextmanager
from pathlib import Path


class _UnicodeString(ctypes.Structure):
    _fields_ = [("length", w.USHORT), ("capacity", w.USHORT), ("buffer", w.LPWSTR)]

    @classmethod
    def from_text(cls, value):
        size = len(value.encode("utf-16-le"))
        return cls(size, size + 2, value)


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [
        ("length", w.ULONG), ("root", w.HANDLE), ("name", ctypes.POINTER(_UnicodeString)),
        ("attributes", w.ULONG), ("security", w.LPVOID), ("quality", w.LPVOID),
    ]


@contextmanager
def project_drive(workspace: Path):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    nt = ctypes.WinDLL("ntdll")
    target = _UnicodeString.from_text("\\??\\" + str(workspace))
    buffer = ctypes.create_unicode_buffer(32768)
    handle = w.HANDLE()
    drive = None
    for letter in reversed("DEFGHIJKLMNOPQRSTUVWXYZ"):
        name = letter + ":"
        obj = _UnicodeString.from_text("\\??\\" + name)
        attrs = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), None, ctypes.pointer(obj), 0x40, None, None)
        if kernel.QueryDosDeviceW(name, buffer, len(buffer)):
            if os.path.normcase(buffer.value) != os.path.normcase(target.buffer):
                continue
            status = nt.NtOpenSymbolicLinkObject(ctypes.byref(handle), 1, ctypes.byref(attrs))
        elif ctypes.get_last_error() == 2:  # ERROR_FILE_NOT_FOUND
            status = nt.NtCreateSymbolicLinkObject(ctypes.byref(handle), 1, ctypes.byref(attrs), ctypes.byref(target))
        else:
            continue
        if status < 0:
            continue
        # Recheck under the open handle in case another launcher won the race.
        if kernel.QueryDosDeviceW(name, buffer, len(buffer)) and os.path.normcase(buffer.value) == os.path.normcase(target.buffer):
            drive = name + "\\"
            break
        kernel.CloseHandle(handle)
        handle = w.HANDLE()
    try:
        yield drive
    finally:
        if handle.value:
            kernel.CloseHandle(handle)
