"""bash：参数数组、白名单、cwd 越界拒绝。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run

from forchat import registry, tools  # noqa: F401
from forchat.tools.run_command import _resolve_executable


def test_run_command_allowlist_and_cwd() -> None:
    ok = registry.execute("bash", json.dumps({
        "command": [sys.executable, "-c", "print('cmd-ok')"],
    }))
    assert "exit=0" in ok and "cmd-ok" in ok, ok

    denied = registry.execute("bash", json.dumps({
        "command": ["definitely-not-allowed", "--version"],
    }))
    assert "白名单" in denied or "找不到可执行" in denied, denied

    outside = registry.execute("bash", json.dumps({
        "command": [sys.executable, "-c", "print(1)"],
        "cwd": "../",
    }))
    assert "cwd 越界" in outside, outside

    absolute = registry.execute("bash", json.dumps({
        "command": [sys.executable, "-c", "print('absolute-ok')"],
        "cwd": str(Path.cwd()),
    }))
    assert "exit=0" in absolute and "absolute-ok" in absolute, absolute


def test_absolute_current_interpreter_ignores_path_alias() -> None:
    interpreter = Path(sys.executable).resolve()
    path_alias = interpreter.parent / "WindowsApps" / interpreter.name
    with (
        patch.dict("os.environ", {"FORCHAT_COMMAND_ALLOWLIST": interpreter.name}),
        patch("forchat.tools.run_command.shutil.which", return_value=str(path_alias)) as which,
    ):
        assert _resolve_executable(str(interpreter)) == (str(interpreter), None)
        which.assert_not_called()


def test_missing_windows_python_uses_host_and_respects_allowlist(monkeypatch):
    if sys.platform != "win32":
        return
    from forchat.tools._windows_python import python_fallback

    monkeypatch.setenv("FORCHAT_COMMAND_ALLOWLIST", "python")
    monkeypatch.setattr("shutil.which", lambda _: None)
    assert _resolve_executable("python") == (sys.executable, None)
    assert _resolve_executable("python3")[0] is None
    interpreter = str(Path("venv") / "Scripts" / "python.exe")
    assert python_fallback("python", interpreter) == interpreter
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert _resolve_executable("python")[0] is None


def test_store_alias_yields_to_project_interpreter_later_on_path(monkeypatch):
    if sys.platform != "win32":
        return
    from forchat.tools import _windows_python

    stub = r"C:\aliases\python.exe"
    real = r"C:\project\.venv\Scripts\python.exe"
    monkeypatch.setattr(_windows_python, "_store_stub", lambda exe: exe == stub)
    monkeypatch.setattr("os.get_exec_path", lambda: ["aliases", "venv"])
    monkeypatch.setattr("shutil.which", lambda name, path: stub if path == "aliases" else real)
    assert _windows_python.python_fallback("python", stub) == real


def test_absolute_command_still_requires_current_allowed_interpreter() -> None:
    interpreter = Path(sys.executable).resolve()
    other = interpreter.parent / "WindowsApps" / interpreter.name
    with patch.dict("os.environ", {"FORCHAT_COMMAND_ALLOWLIST": interpreter.name}):
        executable, error = _resolve_executable(str(other))
        assert executable is None and error and "不允许执行绝对路径命令" in error
    with patch.dict("os.environ", {"FORCHAT_COMMAND_ALLOWLIST": "git"}):
        executable, error = _resolve_executable(str(interpreter))
        assert executable is None and error and "不在白名单" in error


def test_shell_text_and_serialized_argv_use_the_same_command_tool():
    out = registry.execute("bash", json.dumps({"command": "echo shell-text-ok"}))
    assert "exit=0" in out and "stdout:\nshell-text-ok" in out
    argv = [sys.executable, "-c", "print('argv-ok')"]
    out = registry.execute("bash", json.dumps({"command": json.dumps(argv)}))
    assert "exit=0" in out and "stdout:\nargv-ok" in out
    denied = registry.execute("bash", '{"command":"echo hi","shell":"false"}')
    assert denied.startswith("错误")


def test_low_memory_package_worker_default_and_explicit_override(monkeypatch):
    from forchat.isolation import memory_scope

    monkeypatch.delenv("PNPM_MAX_WORKERS", raising=False)
    args = json.dumps({"command": [sys.executable, "-c", "import os;print(os.getenv('PNPM_MAX_WORKERS'))"]})
    with memory_scope(512):
        assert "stdout:\n1" in registry.execute("bash", args)
        monkeypatch.setenv("PNPM_MAX_WORKERS", "2")
        assert "stdout:\n2" in registry.execute("bash", args)


def test_windows_native_exit_survives_output_filter():
    if sys.platform == "win32":
        cmd = "& '" + sys.executable.replace("'", "''") + "' -c 'raise SystemExit(9)' | Select-Object -Last 1"
        assert "exit=9" in registry.execute("bash", json.dumps({"command": cmd}))


def test_windows_compound_python_lookup_preserves_pipeline_and_later_path(tmp_path, monkeypatch):
    if sys.platform != "win32":
        return
    import os

    from forchat.tools import _windows_python

    placeholder = tmp_path / "python3.cmd"
    placeholder.write_text("@echo placeholder\n@exit /b 9\n")
    activated = tmp_path / "activated"
    activated.mkdir()
    (activated / "python3.cmd").write_text("@echo activated-python\n")
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    is_store_stub = _windows_python._store_stub
    monkeypatch.setattr(_windows_python, "_store_stub", lambda path: Path(path) == placeholder or is_store_stub(path))
    script = ('python3 --version 2>&1; python3 -c "print(1)" 2>&1 | Select-Object -First 3; '
              '\'from-pipeline\' | python3 -c "print(input())"; '
              "$env:Path = '" + str(activated).replace("'", "''") + ";' + $env:Path; python3 --version")
    out = registry.execute("bash", json.dumps({"command": script}))
    stdout = out.split("stdout:\n")[-1].splitlines()
    assert "exit=0" in out and stdout[0].startswith("Python 3."), out
    assert stdout[1:] == ["1", "from-pipeline", "activated-python"], out


def test_worker_cannot_bulk_terminate_desktop_processes():
    from forchat.tools._process_cleanup import guarded_powershell

    for cmd in (
        "Get-Process electron | Where-Object {$_.Path -like '*node_modules*'} | ForEach-Object {$_.Kill()}",
        "Stop-Process -Id 121,132,143 -Force -ErrorAction SilentlyContinue",
        "taskkill.exe /IM electron.exe /F",
    ):
        assert guarded_powershell(cmd)[1]


def test_worker_electron_probe_never_launches_a_modal_on_the_desktop():
    from forchat.tools._process_cleanup import guarded_powershell

    command = (r"$exe='Z:\node_modules\electron\dist\electron.exe'; $dir='Z:\pages\contacts\.probe'; "
               "Start-Process -FilePath $exe -ArgumentList '--no-sandbox','.' -WorkingDirectory $dir")
    assert guarded_powershell(command)[1]
    assert not guarded_powershell(command.replace(r"contacts\.probe", "packaged-app"))[1]


def test_windows_worker_can_only_stop_its_own_child():
    if sys.platform != "win32":
        return
    from forchat import exec as runner

    other = runner.spawn([sys.executable, "-c", "import time;time.sleep(40)"], sandbox=False)
    try:
        refusal = registry.execute("bash", json.dumps({
            "command": f"$otherId={other.pid}; Stop-Process -Id $otherId -Force",
        }))
        assert "exit=1" in refusal and other.poll() is None, refusal
        own = registry.execute("bash", json.dumps({"command":
            "$p=Start-Process powershell -ArgumentList '-NoProfile -Command Start-Sleep 30' "
            "-PassThru -WindowStyle Hidden; Stop-Process -Id $p.Id; $p.WaitForExit(); $p.HasExited"}))
        assert "exit=0" in own and "True" in own, own
    finally:
        other.kill()
        other.communicate(timeout=5)
        runner.release(other)


def test_timeout_retains_the_last_startup_diagnostic():
    result = registry.execute("bash", json.dumps({
        "command": [sys.executable, "-c",
                    "import time; print('stage: waiting for window', flush=True); time.sleep(8)"],
        "timeout_seconds": 1,
    }))
    assert result.startswith("错误：命令超时") and "stdout:\nstage: waiting for window" in result


def test_packaging_failures_distinguish_resource_and_policy_errors():
    argv = [sys.executable, "--version"]
    cases = [(1, "Array buffer allocation failed", "进程内存耗尽")]
    if sys.platform == "win32":
        cases.append((4551, "execution denied", "Windows 应用控制拒绝执行"))
    for code, stderr, diagnostic in cases:
        receipt = subprocess.CompletedProcess(argv, code, stdout="", stderr=stderr)
        with patch("forchat.tools.run_command.subproc.run", return_value=receipt):
            result = registry.execute("bash", json.dumps({"command": argv}))
        assert f"exit={code}" in result and diagnostic in result


def main() -> int:
    return run("bash 自检", [
        ("白名单与 cwd", test_run_command_allowlist_and_cwd),
        ("当前解释器绝对路径不经 PATH", test_absolute_current_interpreter_ignores_path_alias),
        ("绝对路径权限不扩大", test_absolute_command_still_requires_current_allowed_interpreter),
    ])


if __name__ == "__main__":
    raise SystemExit(main())


def test_node_gyp_python_default_uses_executable_and_respects_override(monkeypatch):
    if sys.platform != "win32":
        return
    import shutil

    from forchat.tools._windows_python import python_fallback
    monkeypatch.delenv("PYTHON", raising=False)
    expected = python_fallback("python", shutil.which("python")) or sys.executable
    args = json.dumps({"command": [sys.executable, "-c", "import os; print(os.environ['PYTHON'])"]})
    assert "stdout:\n" + expected in registry.execute("bash", args)
    monkeypatch.setenv("PYTHON", "chosen-python")
    assert "stdout:\nchosen-python" in registry.execute("bash", args)


def test_silent_failed_shell_probe_explains_its_nonzero_status(tmp_path):
    if sys.platform != "win32":
        return
    from forchat.isolation import workspace_scope
    with workspace_scope(tmp_path):
        result = registry.execute("bash", json.dumps({
            "command": "Get-Item -LiteralPath ./absent -ErrorAction SilentlyContinue"
        }))
    assert "exit=1" in result and "PowerShell error id: " in result and "PathNotFound" in result


def test_empty_failed_shell_receipt_recovers_parse_error_without_running_user_code(tmp_path):
    if sys.platform != "win32":
        return
    from forchat.isolation import workspace_scope
    from forchat.tools.run_command import run_command
    with workspace_scope(tmp_path):
        result = run_command("Set-Content should-not-exist text; 'unterminated")
    assert "exit=1" in result and "TerminatorExpectedAtEndOfString" in result
    assert not (tmp_path / "should-not-exist").exists()


def test_packaged_worker_uses_the_desktop_interpreter_only_as_a_fallback(tmp_path, monkeypatch):
    import os
    import sys

    import pytest

    from forchat.tools import _windows_python as python

    if os.name!="nt":
        pytest.skip("Windows Store aliases")
    fallback=tmp_path/"python.exe"
    fallback.write_bytes(b"fixture")
    monkeypatch.setattr(sys,"frozen",True,raising=False)
    monkeypatch.setenv("FORCHAT_PYTHON",str(fallback))
    monkeypatch.setattr(python,"_store_stub",lambda path:str(path).endswith("store.exe"))
    monkeypatch.setattr(python.os,"get_exec_path",lambda:[])
    assert python.python_fallback("python","store.exe")==str(fallback)
    assert python.python_fallback("python3",None)==str(fallback)
    assert python.python_fallback("python","environment.exe")=="environment.exe"
    monkeypatch.setenv("FORCHAT_PYTHON","relative/python.exe")
    assert python.python_fallback("python",None) is None
