import ctypes
import os
import shutil
import sys
from unittest.mock import patch

import pytest

from forchat import subproc
from forchat.primitives import IsolationPolicy
from forchat.tools._process_cleanup import referenced_script_problem
from forchat.tools.run_command import run_command


@pytest.mark.skipif(os.name != "nt", reason="Windows console visibility")
def test_worker_requests_visible_console_only_by_explicit_argument():
    from subprocess import CompletedProcess
    with patch("forchat.subproc.run",return_value=CompletedProcess([],0,"ok","")) as call:
        run_command("Write-Output ok")
        assert not call.call_args.kwargs.get("show_window")
        assert "Start-Process:WindowStyle" in call.call_args.args[0][-1]
        run_command("Write-Output ok",show_window=True)
        assert call.call_args.kwargs["show_window"]
        assert "Start-Process:WindowStyle" not in call.call_args.args[0][-1]


def test_nested_probe_is_checked_before_launch(tmp_path):
    script = tmp_path / "probe file.ps1"
    script.write_text("""for ($i=0; $i -lt 240; $i++) {
      $out = node -e "http.get({path:'/json/version'},done)" $port
      Start-Sleep -Milliseconds 500
    }""", encoding="utf8")
    command = 'powershell -NoProfile -File "probe file.ps1"'
    assert "轮询" in referenced_script_problem(command, tmp_path, tmp_path)
    script.write_text("Get-Process msedge | Stop-Process -Force", encoding="utf8")
    assert "清理" in referenced_script_problem(command, tmp_path, tmp_path)
    script.write_text("node build.js", encoding="utf8")
    assert referenced_script_problem(command, tmp_path, tmp_path) is None


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object")
@pytest.mark.parametrize("quota", [0, 128])
def test_returned_command_reaps_its_grandchild(tmp_path, quota):
    script = tmp_path / "parent.py"
    script.write_text(
        "import subprocess,sys\n"
        "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(20)'],"
        "creationflags=subprocess.CREATE_NO_WINDOW)\n"
        "print(p.pid,flush=True)\n", encoding="utf8")
    result = subproc.run([sys.executable, str(script)], tmp_path, timeout=6, memory_mb=quota)
    assert result.returncode == 0
    pid = int(result.stdout.strip())
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if handle:
        try:
            assert kernel.WaitForSingleObject(ctypes.c_void_p(handle), 2000) == 0
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))


@pytest.mark.skipif(os.name != "nt", reason="Windows console visibility")
def test_confined_shell_gives_nested_console_program_a_hidden_console(tmp_path):
    probe = tmp_path / "visibility.py"
    probe.write_text(
        "import ctypes\n"
        "hwnd=ctypes.windll.kernel32.GetConsoleWindow()\n"
        "print('VISIBLE='+str(bool(ctypes.windll.user32.IsWindowVisible(hwnd))))\n",
        encoding="utf8")
    result = subproc.run(
        [shutil.which("pwsh") or shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-Command",
         f"$ErrorActionPreference='Stop'; New-PSDrive -Name Probe -PSProvider FileSystem -Root '{tmp_path}' | Out-Null;"
         f" Set-Location Probe:\\; & '{sys.executable}' '{probe}' | Out-String; exit $LASTEXITCODE"],
        tmp_path, timeout=30, isolation=IsolationPolicy(network="none"))
    assert result.returncode == 0 and "VISIBLE=False" in result.stdout, (result.stdout, result.stderr)
def test_project_preview_cannot_create_a_scheduled_task():
    from forchat.tools._process_cleanup import guarded_powershell

    launch, problem = guarded_powershell("schtasks.exe /Create")
    assert not launch and "宿主验收工具" in problem
    launch, problem = guarded_powershell("Write-Output ready")
    assert launch and problem is None
