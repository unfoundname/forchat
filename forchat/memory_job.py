"""Windows Job Objects and admission of a suspended child process."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import sys


class MemoryJobError(RuntimeError):
    """Run-level memory quota could not be installed."""


JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_TIME = 0x00000004
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
JOB_OBJECT_BASIC_PROCESS_ID_LIST = 3
_MORE_DATA = 234
CREATE_SUSPENDED = 0x00000004
_SNAPSHOT_THREADS = 0x00000004
_THREAD_SUSPEND_RESUME = 0x0002
_THREAD_QUERY_LIMITED_INFORMATION = 0x0800
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001
_INVALID_HANDLE = w.HANDLE(-1).value


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _BASIC_LIMIT(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", w.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", w.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", w.DWORD),
        ("SchedulingClass", w.DWORD),
    ]


class _EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BASIC_LIMIT),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _THREAD_ENTRY(ctypes.Structure):
    _fields_ = [
        ("size", w.DWORD), ("usage", w.DWORD), ("id", w.DWORD), ("owner", w.DWORD),
        ("priority", w.LONG), ("delta_priority", w.LONG), ("flags", w.DWORD),
    ]


_kernel32 = None
if sys.platform == "win32":
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
if _kernel32 is not None:
    _kernel32.CreateJobObjectW.argtypes = [w.LPVOID, w.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = w.HANDLE
    _kernel32.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
    _kernel32.SetInformationJobObject.restype = w.BOOL
    _kernel32.QueryInformationJobObject.argtypes = [
        w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, ctypes.POINTER(w.DWORD)
    ]
    _kernel32.QueryInformationJobObject.restype = w.BOOL
    _kernel32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    _kernel32.OpenProcess.restype = w.HANDLE
    _kernel32.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = w.BOOL
    _kernel32.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
    _kernel32.TerminateJobObject.restype = w.BOOL
    _kernel32.CloseHandle.argtypes = [w.HANDLE]
    _kernel32.CloseHandle.restype = w.BOOL
    _kernel32.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = w.HANDLE
    _kernel32.Thread32First.argtypes = [w.HANDLE, ctypes.POINTER(_THREAD_ENTRY)]
    _kernel32.Thread32First.restype = w.BOOL
    _kernel32.Thread32Next.argtypes = _kernel32.Thread32First.argtypes
    _kernel32.Thread32Next.restype = w.BOOL
    _kernel32.OpenThread.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    _kernel32.OpenThread.restype = w.HANDLE
    _kernel32.GetProcessIdOfThread.argtypes = [w.HANDLE]
    _kernel32.GetProcessIdOfThread.restype = w.DWORD
    _kernel32.ResumeThread.argtypes = [w.HANDLE]
    _kernel32.ResumeThread.restype = w.DWORD


def _failed(operation: str) -> MemoryJobError:
    if sys.platform != "win32":
        return MemoryJobError(f"{operation} requires Windows")
    return MemoryJobError(f"{operation} failed (WinError {ctypes.get_last_error()})")


def create_run_job(limit_mb: int, cpu_seconds: int = 0):
    if sys.platform != "win32":
        raise MemoryJobError("run-level memory job requires Windows")
    if limit_mb <= 0:
        raise MemoryJobError("run memory limit must be positive")
    if cpu_seconds < 0:
        raise MemoryJobError("run cpu seconds must be non-negative")
    info = _EXTENDED_LIMIT()
    flags = JOB_OBJECT_LIMIT_JOB_MEMORY | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if cpu_seconds:
        flags |= JOB_OBJECT_LIMIT_JOB_TIME
        info.BasicLimitInformation.PerJobUserTimeLimit = int(cpu_seconds) * 10_000_000
    info.BasicLimitInformation.LimitFlags = flags
    info.JobMemoryLimit = int(limit_mb) * 1024 * 1024
    return _create_job(info)


def create_process_job(limit_mb: int):
    if limit_mb <= 0:
        raise MemoryJobError("process memory limit must be positive")
    info = _EXTENDED_LIMIT()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_PROCESS_MEMORY | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    info.ProcessMemoryLimit = int(limit_mb) * 1024 * 1024
    return _create_job(info)


def create_owned_job():
    """Reap the process tree when its owner's last handle closes, without imposing a quota."""
    info = _EXTENDED_LIMIT()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    return _create_job(info)


def _create_job(info: _EXTENDED_LIMIT):
    if _kernel32 is None:
        raise MemoryJobError("memory job requires Windows")
    job = _kernel32.CreateJobObjectW(None, None)
    if not job:
        raise _failed("CreateJobObject")
    ok = _kernel32.SetInformationJobObject(
        job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
    )
    if not ok:
        error = _failed("SetInformationJobObject")
        close(job)
        raise error
    return job


def assign(job, pid: int) -> None:
    if _kernel32 is None:
        raise MemoryJobError("run-level memory job requires Windows")
    handle = _kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
    if not handle:
        raise _failed("OpenProcess")
    try:
        if not _kernel32.AssignProcessToJobObject(job, handle):
            raise _failed("AssignProcessToJobObject")
    finally:
        _kernel32.CloseHandle(handle)


def resume_initial_thread(pid: int) -> None:
    """Resume the only thread in a child created with CREATE_SUSPENDED."""
    if _kernel32 is None:
        raise MemoryJobError("suspended child admission requires Windows")
    snapshot = _kernel32.CreateToolhelp32Snapshot(_SNAPSHOT_THREADS, 0)
    if snapshot == _INVALID_HANDLE:
        raise _failed("CreateToolhelp32Snapshot")
    thread_id = None
    entry = _THREAD_ENTRY()
    entry.size = ctypes.sizeof(entry)
    try:
        found = _kernel32.Thread32First(snapshot, ctypes.byref(entry))
        while found:
            if entry.owner == pid:
                if thread_id is not None:
                    raise MemoryJobError("expected one initial thread in suspended child")
                thread_id = entry.id
            entry.size = ctypes.sizeof(entry)
            found = _kernel32.Thread32Next(snapshot, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snapshot)
    if thread_id is None:
        raise MemoryJobError("suspended child has no initial thread")
    handle = _kernel32.OpenThread(_THREAD_SUSPEND_RESUME | _THREAD_QUERY_LIMITED_INFORMATION, False, thread_id)
    if not handle:
        raise _failed("OpenThread")
    try:
        if _kernel32.GetProcessIdOfThread(handle) != pid:
            raise MemoryJobError("suspended thread does not belong to child")
        previous = _kernel32.ResumeThread(handle)
        if previous == 0xFFFFFFFF:
            raise _failed("ResumeThread")
        if previous != 1:
            raise MemoryJobError("unexpected initial thread suspend count")
    finally:
        _kernel32.CloseHandle(handle)


def process_ids(job) -> set[int]:
    """Read the kernel's live membership, including descendants whose launcher has exited."""
    if _kernel32 is None or not job:
        raise MemoryJobError("需要有效的 Windows 作业对象")
    capacity = 32
    while capacity <= 1_048_576:
        # JOBOBJECT_BASIC_PROCESS_ID_LIST has two DWORDs followed by ULONG_PTRs.
        header = 2 * ctypes.sizeof(w.DWORD)
        data = ctypes.create_string_buffer(header + capacity * ctypes.sizeof(ctypes.c_size_t))
        ok = _kernel32.QueryInformationJobObject(
            job, JOB_OBJECT_BASIC_PROCESS_ID_LIST, data, ctypes.sizeof(data), None
        )
        if sys.platform != "win32":
            raise _failed("QueryInformationJobObject")
        error = ctypes.get_last_error()
        assigned, returned = (w.DWORD * 2).from_buffer(data)
        if ok and returned == assigned and returned <= capacity:
            return set((ctypes.c_size_t * returned).from_buffer(data, header))
        if not ok and error != _MORE_DATA:
            raise _failed("QueryInformationJobObject")
        capacity = max(capacity * 2, assigned)
    raise MemoryJobError("进程列表过大，暂时无法核对全部成员")


def close(job) -> None:
    if job and _kernel32 is not None:
        _kernel32.CloseHandle(job)


def terminate(job) -> bool:
    return bool(job and _kernel32 is not None and _kernel32.TerminateJobObject(job, 1))
