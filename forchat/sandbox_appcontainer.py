"""Windows AppContainer launcher: no network capability, filesystem scoped.

This is a process-level backend. It runs a child inside a fresh AppContainer
profile, grants the profile access to the workspace, and inherits stdio so the
existing subprocess contract still works.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from . import exec as exec_mod
from .sandbox_project_drive import project_drive

PREFIX = "forchat-appcontainer-run:"
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
STARTF_USESTDHANDLES = 0x100
# DeriveCapabilitySidsFromName("ForChatRuntimeRead"); grants read, never network.
RUNTIME_READ_SID = (
    "S-1-15-3-1024-2380462041-293332319-325451357-1911558928-"
    "1562215634-2021420045-4014032659-63470212"
)

_userenv = ctypes.WinDLL("userenv", use_last_error=True)
_advapi = ctypes.WinDLL("advapi32", use_last_error=True)
_kernel = ctypes.WinDLL("kernel32", use_last_error=True)


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", w.DWORD)]


class SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", ctypes.c_void_p),
        ("Capabilities", ctypes.POINTER(SID_AND_ATTRIBUTES)),
        ("CapabilityCount", w.DWORD),
        ("Reserved", w.DWORD),
    ]


class STARTUPINFO(ctypes.Structure):
    _fields_ = [
        ("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR),
        ("lpTitle", w.LPWSTR), ("dwX", w.DWORD), ("dwY", w.DWORD),
        ("dwXSize", w.DWORD), ("dwYSize", w.DWORD), ("dwXCountChars", w.DWORD),
        ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD),
        ("dwFlags", w.DWORD), ("wShowWindow", w.WORD), ("cbReserved2", w.WORD),
        ("lpReserved2", ctypes.c_void_p), ("hStdInput", w.HANDLE),
        ("hStdOutput", w.HANDLE), ("hStdError", w.HANDLE),
    ]


class STARTUPINFOEX(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFO), ("lpAttributeList", ctypes.c_void_p)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", w.HANDLE), ("hThread", w.HANDLE),
        ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD),
    ]


class SandboxError(RuntimeError):
    pass


def _set_signatures() -> None:
    _userenv.CreateAppContainerProfile.argtypes = [
        w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, ctypes.c_void_p, w.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _userenv.CreateAppContainerProfile.restype = ctypes.c_long
    _userenv.DeleteAppContainerProfile.argtypes = [w.LPCWSTR]
    _userenv.DeleteAppContainerProfile.restype = ctypes.c_long
    _userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [
        w.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
    ]
    _userenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
    _advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.LPWSTR)]
    _advapi.ConvertSidToStringSidW.restype = w.BOOL
    _advapi.ConvertStringSidToSidW.argtypes = [w.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    _advapi.ConvertStringSidToSidW.restype = w.BOOL
    _advapi.FreeSid.argtypes = [ctypes.c_void_p]
    _advapi.FreeSid.restype = ctypes.c_void_p
    _advapi.GetNamedSecurityInfoW.argtypes = [
        w.LPCWSTR, w.DWORD, w.DWORD,
        *[ctypes.POINTER(ctypes.c_void_p)] * 5,
    ]
    _advapi.GetNamedSecurityInfoW.restype = w.DWORD
    _advapi.GetAce.argtypes = [ctypes.c_void_p, w.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    _advapi.GetAce.restype = w.BOOL
    _advapi.EqualSid.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _advapi.EqualSid.restype = w.BOOL
    _kernel.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_size_t),
    ]
    _kernel.InitializeProcThreadAttributeList.restype = w.BOOL
    _kernel.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    _kernel.DeleteProcThreadAttributeList.restype = None
    _kernel.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p, w.DWORD, ctypes.c_size_t, ctypes.c_void_p,
        ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p,
    ]
    _kernel.UpdateProcThreadAttribute.restype = w.BOOL
    _kernel.CreateProcessW.argtypes = [
        w.LPCWSTR, w.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, w.BOOL,
        w.DWORD, ctypes.c_void_p, w.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p,
    ]
    _kernel.CreateProcessW.restype = w.BOOL
    _kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    _kernel.WaitForSingleObject.restype = w.DWORD
    _kernel.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    _kernel.GetExitCodeProcess.restype = w.BOOL
    _kernel.CloseHandle.argtypes = [w.HANDLE]
    _kernel.CloseHandle.restype = w.BOOL
    _kernel.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel.LocalFree.restype = ctypes.c_void_p


def _check(ok: int, label: str) -> None:
    if not ok:
        raise SandboxError(f"{label} failed: Win32 {ctypes.get_last_error()}")


def _sid_text(sid: ctypes.c_void_p) -> str:
    text = w.LPWSTR()
    _check(_advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)), "ConvertSidToStringSid")
    try:
        return str(text.value)
    finally:
        _kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))


def _grant(path: Path, sid: str, mode: str, *, inherit: bool = True) -> None:
    access = "M" if mode == "workspace-write" else "RX"
    inheritance = "(OI)(CI)" if inherit else ""
    proc = exec_mod.run_simple(
        ["icacls", str(path), "/grant", f"*{sid}:{inheritance}{access}"],
        scrub=False, timeout=120,
    )
    if proc.returncode != 0:
        raise SandboxError(f"icacls failed for {path}")


def _workspace_granted(path, sid, mode):
    """Avoid re-propagating an identical inheritable ACE across node_modules."""
    acl, desc = ctypes.c_void_p(), ctypes.c_void_p()
    if _advapi.GetNamedSecurityInfoW(str(path), 1, 4, None, None, ctypes.byref(acl), None, ctypes.byref(desc)):
        return False
    try:
        if not acl:
            return False
        mask = 0x1301bf if mode == "workspace-write" else 0x1200a9
        for i in range(ctypes.c_ushort.from_address(acl.value + 4).value):
            ace = ctypes.c_void_p()
            _check(_advapi.GetAce(acl, i, ctypes.byref(ace)), "GetAce")
            kind, flags = (ctypes.c_ubyte * 2).from_address(ace.value)
            if kind == 0 and flags & 15 == 3 and _advapi.EqualSid(ctypes.c_void_p(ace.value + 8), sid):
                if ctypes.c_uint32.from_address(ace.value + 4).value == mask:
                    return True
        return False
    finally:
        _kernel.LocalFree(desc)


def _git_stage(label):
    if os.environ.get("FORCHAT_GIT_TIMING") == "1":
        import time
        print(f"FORCHAT_GIT_STAGE {time.perf_counter():.6f} {label}", file=sys.stderr, flush=True)


def _remove_grant(path: Path, sid: str) -> bool:
    proc = exec_mod.run_simple(
        ["icacls", str(path), "/remove:g", f"*{sid}"], scrub=False, timeout=60,
    )
    return proc.returncode == 0


def _runtime_acl_ready(path: Path, read_sid, package_sid) -> bool:
    dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    result = _advapi.GetNamedSecurityInfoW(
        str(path), 1, 4, None, None, ctypes.byref(dacl), None, ctypes.byref(descriptor),
    )
    try:
        if result != 0 or not dacl:
            return False
        read_allowed = False
        count = ctypes.c_ushort.from_address(dacl.value + 4).value  # ACL.AceCount
        for index in range(count):
            ace = ctypes.c_void_p()
            _check(_advapi.GetAce(dacl, index, ctypes.byref(ace)), "GetAce")
            kind = ctypes.c_ubyte.from_address(ace.value).value
            if kind not in (0, 1):  # ACCESS_ALLOWED_ACE / ACCESS_DENIED_ACE
                continue
            trustee = ctypes.c_void_p(ace.value + 8)
            if _advapi.EqualSid(trustee, package_sid):
                return False
            if _advapi.EqualSid(trustee, read_sid):
                if kind == 1:
                    return False
                mask = ctypes.c_uint32.from_address(ace.value + 4).value
                read_allowed |= mask & 0x1200A9 == 0x1200A9  # FILE_GENERIC_READ | EXECUTE
        return read_allowed
    finally:
        if descriptor:
            _kernel.LocalFree(descriptor)


def _runtime_read_ready(root: Path, package_sid: str) -> bool:
    allocated = []
    try:
        for text in (RUNTIME_READ_SID, package_sid):
            sid = ctypes.c_void_p()
            _check(_advapi.ConvertStringSidToSidW(text, ctypes.byref(sid)), "runtime SID")
            allocated.append(sid)
        version = f"{sys.version_info.major}{sys.version_info.minor}"
        paths = [root, root / "python.exe", root / f"python{version}.dll",
                 root / "Lib" / "encodings" / "__init__.py", root / "DLLs" / "_ctypes.pyd"]
        return all(_runtime_acl_ready(path, *allocated) for path in paths if path.exists())
    finally:
        for sid in allocated:
            _kernel.LocalFree(sid)


def ensure_runtime_read(workspace: Path, sid: str | None = None) -> None:
    """Keep runtime readable by both Windows launchers without granting write."""
    if sid is None:
        profile_sid = ctypes.c_void_p()
        result = _userenv.DeriveAppContainerSidFromAppContainerName(
            _profile_name(workspace), ctypes.byref(profile_sid),
        )
        if result != 0:
            raise SandboxError(f"DeriveAppContainerSid failed: HRESULT {result}")
        try:
            sid = _sid_text(profile_sid)
        finally:
            _advapi.FreeSid(profile_sid)
    roots = {Path(sys.base_prefix)}
    for root in roots:
        if not root.is_dir():
            continue
        try:
            if _runtime_read_ready(root, sid):
                continue
            _grant(root, RUNTIME_READ_SID, "read-only")
            # A package-SID ACE makes this directory inaccessible to the ACL
            # launcher's Low token. Replace only our old runtime grant; retain
            # the workspace's package grant and all unrelated principals.
            if root.resolve() != workspace and not _remove_grant(root, sid):
                raise SandboxError(f"cannot migrate runtime read grant for {root}")
        except SandboxError:
            # The workspace grant is the security boundary; runtime grants are
            # best-effort so system interpreters and locked-down installs work.
            pass


def _grant_extra_read(sid: str) -> None:
    for raw in os.environ.get("FORCHAT_SANDBOX_READ_ROOTS", "").split(os.pathsep):
        if not raw:
            continue
        root = Path(raw).resolve()
        if root.is_dir():
            _grant(root, sid, "read-only")
            if root.parent.is_dir():
                _grant(root.parent, sid, "read-only", inherit=False)


def _profile_name(workspace: Path) -> str:
    # One stable profile per user; workspace access is still granted per path.
    if os.environ.get("FORCHAT_SANDBOX_PROJECT") == "1":
        identity = os.path.normcase(str(workspace.resolve())) + "|" + os.environ.get("FORCHAT_SANDBOX_MODE", "")
        return "ForChatProject." + hashlib.sha256(identity.encode()).hexdigest()[:32]
    return "ForChatRuntime"


def spawn_confined(cmd: list[str], cwd: Path, mode: str = "workspace-write", *, working_directory: Path | None = None) -> int:
    _git_stage("launcher")
    if os.environ.get("FORCHAT_SANDBOX_PROJECT") == "1":
        with project_drive(cwd.resolve()) as drive:
            os.environ.pop("FORCHAT_NODE_PROJECT_DRIVE", None)
            if drive:
                os.environ["FORCHAT_NODE_PROJECT_DRIVE"] = drive
                gateway = os.environ.get("FORCHAT_PNPM_GATEWAY")
                if gateway and Path(gateway).is_relative_to(cwd):
                    mapped = Path(drive) / Path(gateway).relative_to(cwd)
                    os.environ["FORCHAT_PNPM_GATEWAY"] = str(mapped)
                    os.environ["PATH"] = os.pathsep.join(
                        str(mapped.parent) if Path(part) == Path(gateway).parent else part
                        for part in os.environ.get("PATH", "").split(os.pathsep))
            return _spawn_confined(cmd, cwd, mode, working_directory)
    return _spawn_confined(cmd, cwd, mode, working_directory)


def _prepare_profile(name, workspace, mode):
    sid = ctypes.c_void_p()
    result = _userenv.CreateAppContainerProfile(name, name, "ForChat", None, 0,
                                                ctypes.byref(sid))
    if result != 0:
        # ERROR_ALREADY_EXISTS: reuse the stable profile created by an earlier run.
        if ctypes.c_ulong(result).value & 0xFFFFFFFF != 0x800700B7:
            raise SandboxError(f"CreateAppContainerProfile failed: HRESULT {result}")
        result = _userenv.DeriveAppContainerSidFromAppContainerName(name, ctypes.byref(sid))
        if result != 0:
            raise SandboxError(f"DeriveAppContainerSid failed: HRESULT {result}")
    try:
        sid_text = _sid_text(sid)
        if os.environ.get("FORCHAT_SANDBOX_PROJECT") == "1" and mode == "workspace-write":
            temp = workspace / ".forchat-sandbox-tmp"
            if temp.resolve() != temp:
                raise SandboxError("project temp directory resolves outside its assigned path")
            temp.mkdir(exist_ok=True)
        _git_stage("workspace_acl")
        if not _workspace_granted(workspace, sid, mode):
            _grant(workspace, sid_text, mode)
        _git_stage("runtime_acl")
        # A profile can outlive an interpreter install or an ACL reset. Ensure
        # this runtime's read grant every time; a marker cannot prove access.
        ensure_runtime_read(workspace, sid_text)
        if os.environ.get("FORCHAT_SANDBOX_PROJECT") != "1":
            _grant_extra_read(sid_text)
        return sid
    except BaseException:
        _kernel.LocalFree(sid)
        raise


def _spawn_confined(cmd: list[str], cwd: Path, mode: str, working_directory: Path | None) -> int:
    if sys.platform != "win32":
        raise SandboxError("AppContainer is Windows-only")
    workspace = Path(cwd).resolve()
    child_directory = (working_directory or workspace).resolve()
    if not child_directory.is_relative_to(workspace):
        raise SandboxError("child working directory is outside workspace")
    from .sandbox_profile_lock import profile_setup
    name = _profile_name(workspace)
    _git_stage("profile_lock")
    with profile_setup(name):
        _git_stage("profile")
        sid = _prepare_profile(name, workspace, mode)
    try:
        size = ctypes.c_size_t()
        _kernel.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        attrs = ctypes.create_string_buffer(size.value)
        _check(_kernel.InitializeProcThreadAttributeList(attrs, 1, 0, ctypes.byref(size)),
               "InitializeProcThreadAttributeList")
        try:
            capability_names = [RUNTIME_READ_SID]
            if os.environ.get("FORCHAT_SANDBOX_NETWORK") == "allow":
                capability_names.append("S-1-15-3-1")  # internetClient
            capability_sids = []
            try:
                for name in capability_names:
                    capability_sid = ctypes.c_void_p()
                    _check(_advapi.ConvertStringSidToSidW(name, ctypes.byref(capability_sid)),
                           "ConvertStringSidToSid(capability)")
                    capability_sids.append(capability_sid)
                capability_array = (SID_AND_ATTRIBUTES * len(capability_sids))(*[
                    SID_AND_ATTRIBUTES(cap, 4) for cap in capability_sids  # SE_GROUP_ENABLED
                ])
                caps = SECURITY_CAPABILITIES(sid, capability_array, len(capability_sids), 0)
                _check(_kernel.UpdateProcThreadAttribute(
                    attrs, 0, PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                    ctypes.byref(caps), ctypes.sizeof(caps), None, None,
                ), "UpdateProcThreadAttribute")
            except Exception:
                for capability_sid in capability_sids:
                    _kernel.LocalFree(capability_sid)
                raise
            startup = STARTUPINFOEX()
            startup.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEX)
            startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            import msvcrt

            startup.StartupInfo.hStdInput = w.HANDLE(msvcrt.get_osfhandle(sys.stdin.fileno()))
            startup.StartupInfo.hStdOutput = w.HANDLE(msvcrt.get_osfhandle(sys.stdout.fileno()))
            startup.StartupInfo.hStdError = w.HANDLE(msvcrt.get_osfhandle(sys.stderr.fileno()))
            startup.lpAttributeList = ctypes.cast(attrs, ctypes.c_void_p)
            process = PROCESS_INFORMATION()
            flags = exec_mod.windows_sandbox_flags(cmd[0], EXTENDED_STARTUPINFO_PRESENT, startup.StartupInfo)
            application = cmd[0] if os.path.isabs(cmd[0]) and Path(cmd[0]).is_file() else None
            command = ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd))
            try:
                _git_stage("create_child")
                _check(_kernel.CreateProcessW(
                    application, command, None, None, True,
                    flags,
                    None, str(child_directory), ctypes.byref(startup), ctypes.byref(process),
                ), "CreateProcessW")
            finally:
                for capability_sid in capability_sids:
                    _kernel.LocalFree(capability_sid)
            try:
                _git_stage("child_running")
                _kernel.WaitForSingleObject(process.hProcess, 0xFFFFFFFF)
                _git_stage("child_exited")
                code = w.DWORD()
                _kernel.GetExitCodeProcess(process.hProcess, ctypes.byref(code))
                return int(code.value)
            finally:
                _kernel.CloseHandle(process.hProcess)
                _kernel.CloseHandle(process.hThread)
        finally:
            _kernel.DeleteProcThreadAttributeList(attrs)
    finally:
        if sid:
            _advapi.FreeSid(sid)


def cleanup(workspaces: list[Path]) -> dict:
    """Remove the shared profile and optional workspace ACEs.

    Only call when no ForChat run/plugin is using the profile.
    """
    name = _profile_name(Path.cwd())
    sid = ctypes.c_void_p()
    result = _userenv.DeriveAppContainerSidFromAppContainerName(name, ctypes.byref(sid))
    if result != 0:
        return {"profile_deleted": False, "workspaces_cleaned": [], "reason": "profile not found"}
    try:
        sid_text = _sid_text(sid)
        cleaned: list[str] = []
        for workspace in workspaces:
            resolved = Path(workspace).resolve()
            if not resolved.is_dir():
                continue
            for target in (resolved, resolved / ".forchat-sandbox-tmp"):
                if target.exists():
                    if _remove_grant(target, sid_text):
                        cleaned.append(str(target))
        deleted = _userenv.DeleteAppContainerProfile(name) == 0
        return {"profile_deleted": deleted, "workspaces_cleaned": cleaned}
    finally:
        _advapi.FreeSid(sid)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--cleanup" in args:
        workspaces = [
            Path(args[i + 1]).resolve()
            for i, item in enumerate(args[:-1])
            if item == "--workspace"
        ]
        try:
            result = cleanup(workspaces)
        except SandboxError as exc:
            print(f"{PREFIX} {exc}", file=sys.stderr)
            return 127
        print(json.dumps(result, ensure_ascii=False))
        return 0
    try:
        index = args.index("--")
    except ValueError:
        print(f"{PREFIX} missing -- command separator", file=sys.stderr)
        return 127
    head, cmd = args[:index], args[index + 1:]
    options = dict(zip(head[::2], head[1::2]))
    workspace = Path(options.get("--workspace", ".")).resolve()
    mode = options.get("--mode", "workspace-write")
    try:
        return spawn_confined(cmd, workspace, mode, working_directory=Path(options.get("--cwd", workspace)))
    except SandboxError as exc:
        print(f"{PREFIX} {exc}", file=sys.stderr)
        return 127
    except Exception as exc:  # noqa: BLE001 - fail closed
        print(f"{PREFIX} {type(exc).__name__}: {exc}", file=sys.stderr)
        return 127


_set_signatures()

if __name__ == "__main__":
    raise SystemExit(main())
