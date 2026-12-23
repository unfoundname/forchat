"""Resolve bare Python commands without launching the Windows Store stub."""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path


def _store_stub(executable: str) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import byref, c_void_p, create_string_buffer, wintypes

    path = Path(executable)
    apps = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps"
    if not path.is_relative_to(apps):
        return False
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, c_void_p,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    open_file.restype = wintypes.HANDLE
    # Read the alias itself, never execute it or follow another reparse target.
    handle = open_file(str(path), 0, 7, None, 3, 0x00200000, None)
    if handle == c_void_p(-1).value:
        return False
    try:
        data = create_string_buffer(16384)
        size = wintypes.DWORD()
        if not kernel.DeviceIoControl(wintypes.HANDLE(handle), 0x900A8, None, 0,
                                      data, len(data), byref(size), None):
            return False
        raw = data.raw[:size.value]
        # IO_REPARSE_TAG_APPEXECLINK, header, version, then the package family.
        return (raw[:4] == b"\x1b\x00\x00\x80"
                and raw[12:].startswith("Microsoft.DesktopAppInstaller_8wekyb3d8bbwe\0".encode("utf-16le")))
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))


def python_fallback(name: str, found: str | None) -> str | None:
    if os.name != "nt" or name.lower() not in {"python", "python.exe", "python3", "python3.exe"}:
        return found
    if found and not _store_stub(found):
        return found
    if found:
        for directory in os.get_exec_path():
            candidate = shutil.which(name, path=directory)
            if candidate and Path(candidate) != Path(found) and not _store_stub(candidate):
                return candidate
    if not getattr(sys, "frozen", False):
        return sys.executable or None
    local = os.environ.get("FORCHAT_PYTHON")
    if local and Path(local).is_absolute() and Path(local).is_file() and not _store_stub(local):
        return local
    return None


def powershell_python_prelude(text: str, allowed: set[str], *, local=False) -> str:
    """Substitute only unresolved commands and confirmed Store stubs at lookup time."""
    names = set(re.findall(r"\bpython(?:3)?(?:\.exe)?\b", text.lower())) & allowed
    entries = []
    for name in sorted(names):
        found = shutil.which(name)
        target = python_fallback(name, found)
        if target and target != found:
            path = target.replace("'", "''")
            stub = (found or "").replace("'", "''")
            entries.append(f"'{name}' = @('{stub}', (Get-Command -CommandType Application -Name '{path}' "
                           "-ErrorAction SilentlyContinue))")
    launcher = local and "py" in allowed and "python" in allowed and not shutil.which("py")
    if not entries and not launcher:
        return ""
    # Only used for unresolved py calls. Keep real launchers and activated environments first.
    fallback = r"""
$forchatPyFallback = {
    if ($args.Count -eq 1 -and $args[0] -in @('-0p','--list-paths')) {
        python -c 'import sys; print(sys.version.split()[0], sys.executable)'
    } elseif ($args.Count -and $args[0] -eq '-3') {
        $forchatPyArgs = @($args | Select-Object -Skip 1)
        python @forchatPyArgs
    } elseif ($args.Count -and $args[0] -match '^-(?:[0-9]|V:|-)') {
        if ($args[0] -ne '--version') { throw 'Requested launcher option needs an installed py launcher' }
        python --version
    } else { python @args }
}
""" if launcher else ""
    return "\n".join([
        fallback,
        "$forchatPythonFallbacks = @{", *entries, "}",
        # Get-Command normally resolves the current PATH first. Keep functions,
        # aliases and newly activated interpreters; substitute the native
        # CommandInfo so PowerShell retains normal argument and pipeline handling.
        "$ExecutionContext.InvokeCommand.PostCommandLookupAction = {",
        "    param($name, $lookup)",
        "    $fallback = $forchatPythonFallbacks[$name]",
        "    if ($fallback -and $fallback[1] -and $lookup.Command.CommandType -eq 'Application' -and",
        "        $lookup.Command.Path -eq $fallback[0]) { $lookup.Command = $fallback[1] }",
        "}",
        "$forchatPreviousNotFound = $ExecutionContext.InvokeCommand.CommandNotFoundAction",
        "$ExecutionContext.InvokeCommand.CommandNotFoundAction = {",
        "    param($name, $lookup)",
        "    $fallback = $forchatPythonFallbacks[$name]",
        "    if ($fallback -and $fallback[1]) { $lookup.Command = $fallback[1] }",
        "    elseif ($name -eq 'py' -and $forchatPyFallback) { $lookup.CommandScriptBlock = $forchatPyFallback }",
        "    elseif ($forchatPreviousNotFound) { $forchatPreviousNotFound.Invoke($name, $lookup) }",
        "}",
        "",
    ])
