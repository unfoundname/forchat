"""Exercise PowerShell state and child lifetime on Windows."""
import os
import shutil
import time
import urllib.error
import urllib.request

import pytest

from forchat.isolation import (
    LocalDevelopment,
    isolation_scope,
    visual_worktree_scope,
    workspace_scope,
)
from forchat.powershell_session import worker_shell, worker_shell_scope
from forchat.tools.run_command import run_command
from forchat.worktree import initialize_snapshot_repository

pytestmark = pytest.mark.skipif(
    os.name != "nt" or not (shutil.which("pwsh") or shutil.which("powershell")),
    reason="requires Windows PowerShell",
)


def test_project_inspection_does_not_repeat_the_assigned_worktree(tmp_path):
    prefix = ".worktrees/run/abcd"
    tree = tmp_path / prefix
    tree.mkdir(parents=True)
    (tree / "here.txt").write_text("ok", encoding="utf8")
    initialize_snapshot_repository(tree)
    with workspace_scope(tmp_path), isolation_scope(LocalDevelopment()), visual_worktree_scope(prefix), worker_shell_scope():
        git = run_command(f"git -C {prefix} status --porcelain; git -C {prefix} log --oneline -3", cwd=prefix)
        listing = run_command(f"Get-ChildItem -Force -Recurse -Depth 2 {prefix} | Select-Object -First 60 FullName")
        literal = run_command(f"Write-Output '{prefix}'")
        argv = run_command(["git", "-C", prefix, "rev-parse", "HEAD"])
        missing = run_command("Get-ChildItem .worktrees/run/another")
    assert "exit=0" in git and "Frozen project input" in git, git
    assert "exit=0" in listing and "here.txt" in listing, listing
    assert prefix in literal.partition("stdout:")[2]
    assert "exit=0" in argv
    assert "exit=0" not in missing


def test_session_bootstrap_does_not_depend_on_windows_command_line_length(tmp_path):
    executable = shutil.which("pwsh") or shutil.which("powershell")
    setup = "$workerInit = '" + "abc" * 6000 + "'"
    with workspace_scope(tmp_path), isolation_scope(LocalDevelopment()), worker_shell_scope():
        session = worker_shell()
        reply = session.run(executable, lambda: setup, "Write-Output $workerInit.Length", tmp_path, 10, {})
        assert reply.returncode == 0 and "18000" in reply.stdout
        next_call = session.run(executable, lambda: "", "Write-Output $workerInit.Length", tmp_path, 10, {})
        assert "18000" in next_call.stdout


@pytest.mark.parametrize("literal", [False,True])
def test_later_command_can_stop_its_own_preview_grandchild_only(tmp_path,literal):
    # Reproduce pwsh -> package runner -> long-lived preview without opening a port.
    import sys
    (tmp_path/"runner.py").write_text(
        "import subprocess, sys\nfrom pathlib import Path\n"
        "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(35)'])\n"
        "Path('child.pid').write_text(str(p.pid))\np.wait(timeout=40)\n",encoding="ascii")
    with workspace_scope(tmp_path), isolation_scope(LocalDevelopment()), worker_shell_scope():
        start = run_command(f"$runner=Start-Process -FilePath '{sys.executable}' -ArgumentList "
                            "'runner.py' -PassThru -WindowStyle Hidden; "
                            "for ($i=0; $i -lt 80 -and !(Test-Path child.pid); $i++) { Start-Sleep -Milliseconds 100 }; "
                            "$preview=[int](Get-Content child.pid); Write-Output $preview")
        assert "exit=0" in start and (tmp_path/"child.pid").is_file(), start
        target = str(int((tmp_path/"child.pid").read_text().strip())) if literal else "$preview"
        with worker_shell_scope():
            foreign = run_command(f"Write-Output check; Stop-Process -Id {target if literal else '(Get-Content child.pid)'} -Force")
            assert "exit=0" not in foreign, foreign
        stop = run_command(f"Get-Content child.pid; Stop-Process -Id {target} -Force; $runner.WaitForExit(4000); $runner.HasExited")
        assert "exit=0" in stop and "True" in stop.partition("stdout:")[2], stop
        assert "exit=0" in run_command("Write-Output still-running")


def test_single_local_child_cleanup_passes_through_the_existing_ownership_check(tmp_path):
    import sys
    (tmp_path/"launched.py").write_text("import time;time.sleep(35)", encoding="ascii")
    with workspace_scope(tmp_path), isolation_scope(LocalDevelopment()), worker_shell_scope():
        result = run_command(
            f"$p = Start-Process -FilePath '{sys.executable}' -ArgumentList 'launched.py' "
            "-WindowStyle Hidden -PassThru; $p.HasExited; $p.Kill(); $p.WaitForExit(4000); $p.HasExited")
        stdout = result.partition("stdout:")[2]
        assert "exit=0" in result and "False" in stdout and "True" in stdout, result
        assert "exit=0" in run_command("Write-Output still-running")


def test_node_fixture_cleanup_is_not_a_bulk_stop_or_an_arbitrary_pid():
    from forchat.tools._process_cleanup import guarded_powershell
    script = """$source = @'
import { spawn } from 'node:child_process';
const child = spawn(process.execPath, ['--version']);
child.kill(); child.kill('SIGKILL');
'@
Write-Output $source"""
    launch,problem = guarded_powershell(script,persistent_local=True)
    assert not problem and script in launch
    conditional="$p = Start-Process node -PassThru; if (-not $p.HasExited) { $p.Kill() }"
    launch,problem=guarded_powershell(conditional,persistent_local=True)
    assert not problem and "Stop-Process -Id $p.Id" in launch
    for invalid in (
        conditional.replace("$p.Kill()", "$other.Kill()"),
        script.replace("child.kill()", "process.kill(123)"),
        "Get-Process | ForEach-Object { $_.Kill() }",
        "Write-Output x; Stop-Process -Id 22,33 -Force",
        "pwsh -Command 'Write-Output x; Stop-Process -Id 123 -Force'",
        "$p=Get-Process -Id 123; $p.Kill()",
    ):
        assert guarded_powershell(invalid,persistent_local=True)[1]


def test_python_source_edit_search_literal_is_data_but_executed_stop_is_not():
    from forchat.tools._process_cleanup import guarded_powershell

    command = """@'
from pathlib import Path
p=Path('tests/media.mjs')
s=p.read_text().replace('speech.kill();','speech?.close();')
p.write_text(s,encoding='utf8')
'@ | python -"""
    checked, problem = guarded_powershell(command,persistent_local=True)
    assert not problem and command in checked
    for other in (command.replace("p.write_text", "target.kill(); p.write_text"),
                  command.replace("speech?.close()", "target.kill()"),
                  command + "\nStop-Process -Name node",
                  command.replace("'speech.kill();'", "speech.kill()")):
        assert guarded_powershell(other,persistent_local=True)[1]


def test_local_python_snippets_preserve_literal_quotes_and_utf8(tmp_path):
    with workspace_scope(tmp_path), isolation_scope(LocalDevelopment()), worker_shell_scope():
        here = run_command("python - <<'PY'\nprint('你好 $env:USERNAME')\nPY")
        direct = run_command(["python", "-c", 'import sys; print("args", repr(sys.argv[1:]))', 'a"b', ''])
        quoted = run_command(r'''$env:TEST='yes'; python -c "
data = 'name,\"张三\"'
print(data)
"''')
        pattern = run_command(r'''"name`"" | Select-String -Pattern "name\""; Write-Output $env:TEST''')
        blank = run_command('@""@ | Set-Content -Encoding utf8 empty.txt')
        no_bom = run_command('"中文`nsecond" | Out-File -FilePath (Join-Path . "text.txt") -Encoding utf8NoBOM')
        ordinary = run_command(r'''Write-Output "C:\"; Write-Output 'python -c "quoted\"literal"' ''')
    assert "exit=0" in here and "你好 $env:USERNAME" in here.partition("stdout:")[2], here
    assert "exit=0" in direct and """args ['a"b', '']""" in direct.partition("stdout:")[2], direct
    assert "exit=0" in quoted and 'name,"张三"' in quoted.partition("stdout:")[2], quoted
    assert "exit=0" in pattern and "yes" in pattern.partition("stdout:")[2], pattern
    assert "exit=0" in blank and not (tmp_path / "empty.txt").read_text(encoding="utf-8-sig").strip()
    assert "exit=0" in no_bom and (tmp_path / "text.txt").read_bytes().startswith("中文".encode()), no_bom
    assert 'C:\\' in ordinary.partition("stdout:")[2] and 'quoted\\"literal' in ordinary.partition("stdout:")[2]


def test_explicit_args_parameter_does_not_silently_run_the_interpreter_with_no_script(tmp_path):
    script = """function Test-Case($label, $args) {
        $p = Start-Process -FilePath $env:FORCHAT_PYTHON -ArgumentList $args -NoNewWindow -Wait -PassThru
        "$label exited $($p.ExitCode)"
    }
    Test-Case 'sample' @('sample.py','one')
    """
    (tmp_path / "sample.py").write_text(
        "import sys\nfrom pathlib import Path\nPath('ran.txt').write_text(sys.argv[1])\n", encoding="utf8")
    with workspace_scope(tmp_path), isolation_scope(LocalDevelopment()), worker_shell_scope():
        run_command("$cmd='saved-worker-command'; $i=101")
        out = run_command(script, timeout_seconds=5)
        assert "sample exited 0" in out and (tmp_path / "ran.txt").is_file(), out
        assert (tmp_path / "ran.txt").read_text() == "one"
        state = run_command('Write-Output "$cmd $i"')
        assert "saved-worker-command 101" in state.partition("stdout:")[2]
        auto = run_command("function Test-Other($first){$args[0]}; Test-Other 'a' 'b'")
        assert "b" in auto.partition("stdout:")[2]


def test_shell_state_is_kept_within_the_worker_and_exit_codes_are_per_call(tmp_path):
    (tmp_path / "src").mkdir()
    with workspace_scope(tmp_path):
        with worker_shell_scope():
            initialized = run_command("Set-Location src; $env:FORCHAT_TEST_MARKER = '保留'")
            assert "exit=0" in initialized, initialized
            result = run_command("Write-Output $env:FORCHAT_TEST_MARKER")
            assert f"cwd={tmp_path / 'src'}" in result and "保留" in result, result
            formatted = run_command("[pscustomobject]@{ OwnRequestColumn = 'first request value' }; 'text after'")
            assert "OwnRequestColumn" in formatted and "first request value" in formatted, formatted
            following = run_command("Write-Output second")
            assert "second" in following and "first request value" not in following, following
            failed = run_command("& $env:FORCHAT_PYTHON -c 'import sys; sys.exit(7)'")
            assert "exit=7" in failed, failed
            failed = run_command("Write-Error 'explicit error'")
            assert "exit=1" in failed and "explicit error" in failed, failed
            succeeded = run_command("Write-Output ok")
            assert "exit=0" in succeeded and "ok" in succeeded, succeeded
            exited = run_command("[Console]::Error.WriteLine('before exit'); exit 5")
            assert "exit=5" in exited and "before exit" in exited, exited
            reset = run_command("if ($env:FORCHAT_TEST_MARKER) { throw 'old shell survived exit' }")
            assert f"cwd={tmp_path}\nexit=0" in reset, reset
        with worker_shell_scope():
            result = run_command("if ($env:FORCHAT_TEST_MARKER) { throw 'worker state leaked' }")
            assert f"cwd={tmp_path}\nexit=0" in result, result


def test_background_preview_is_available_in_a_later_command_and_stops_with_worker(tmp_path):
    (tmp_path / "preview.py").write_text(
        "from http.server import HTTPServer, SimpleHTTPRequestHandler\n"
        "from pathlib import Path\n"
        "with HTTPServer(('127.0.0.1', 0), SimpleHTTPRequestHandler) as server:\n"
        "    Path('port.txt').write_text(str(server.server_port))\n"
        "    server.serve_forever()\n",
        encoding="utf-8",
    )
    with workspace_scope(tmp_path), worker_shell_scope():
        started = run_command(
            "Start-Process -FilePath $env:FORCHAT_PYTHON -ArgumentList preview.py "
            "-RedirectStandardOutput preview.log -RedirectStandardError preview.err"
        )
        assert "exit=0" in started, started
        opened = run_command(
            "$until = (Get-Date).AddSeconds(5); "
            "while (!(Test-Path port.txt) -and (Get-Date) -lt $until) { Start-Sleep -Milliseconds 50 }; "
            "$port = Get-Content port.txt -Raw -ErrorAction Stop; "
            "(Invoke-WebRequest -UseBasicParsing -Uri ('http://127.0.0.1:' + $port)).StatusCode",
            timeout_seconds=10,
        )
        assert "exit=0" in opened and "200" in opened, opened
        port = int((tmp_path / "port.txt").read_text(encoding="utf-8"))
    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2)


def test_timed_out_shell_is_replaced_and_worker_stop_interrupts_commands(tmp_path):
    stopped = False
    with workspace_scope(tmp_path), worker_shell_scope(lambda: stopped):
        result = run_command("Write-Output warmed")
        assert "exit=0" in result, result
        timed = run_command("$env:FORCHAT_RESET_MARKER = 'set'; Start-Sleep 10", timeout_seconds=1)
        assert "命令超时" in timed, timed
        result = run_command("if ($env:FORCHAT_RESET_MARKER) { throw 'session survived timeout' }")
        assert "exit=0" in result, result
        stopped = True
        start = time.monotonic()
        result = run_command("Start-Sleep 10")
        assert "已取消" in result and time.monotonic() - start < 5, result


def test_literal_test_fixture_does_not_attempt_desktop_cleanup(tmp_path):
    from forchat.tools._process_cleanup import guarded_powershell
    source = "const before = " + chr(96) + "for (const item of list) { item.proc.kill(); }" + chr(96) + ";"
    write = "@'\n" + source + "\n'@ | Set-Content sample.cjs -Encoding utf8"
    with workspace_scope(tmp_path), isolation_scope(LocalDevelopment()), worker_shell_scope():
        result = run_command(write)
        assert "exit=0" in result, result
        assert (tmp_path/"sample.cjs").read_text(encoding="utf-8-sig").strip() == source
    for invalid in (write + "; Get-Process | ForEach-Object { $_.Kill() }",
                    write.replace("item.proc.kill()", "process.kill(123)"),
                    write.replace("item.proc.kill()", "taskkill /IM node.exe")):
        assert guarded_powershell(invalid, persistent_local=True)[1]


def test_native_program_exit_survives_truncation_and_following_query(tmp_path):
    import sys

    (tmp_path/"bad.py").write_text(
        "import sys,time\nfor n in range(73): print(n,flush=True)\ntime.sleep(.2)\nsys.exit(7)\n", encoding="utf8")
    cmd = "& '" + sys.executable.replace("'", "''") + "' bad.py"
    with workspace_scope(tmp_path), isolation_scope(LocalDevelopment()), worker_shell_scope():
        for suffix in (" | Select-Object -First 20", " | Select-Object -First 1 -Wait",
                       " | Select-Object -Last 1", "; " + cmd.replace("bad.py", "--version")):
            result = run_command(cmd + suffix)
            assert "exit=7" in result, result
        literal = "node test.js | Select-Object -First 20"
        result = run_command("Write-Output '" + literal + "'")
        assert "exit=0" in result and "stdout:\n" + literal in result
        assert "exit=0" in run_command("Get-ChildItem | Select-Object -First 1")


def test_duplicate_listing_flag_and_unix_discard_redirect(tmp_path):
    (tmp_path/"here.txt").write_text("here")
    with workspace_scope(tmp_path), isolation_scope(LocalDevelopment()), worker_shell_scope():
        flags = run_command('$w="."; Get-ChildItem -Force "$w" -Force | Select-Object Name')
        assert "exit=0" in flags and "here.txt" in flags
        discard = run_command("Get-ChildItem . 2>/dev/null")
        assert "exit=0" in discard and "here.txt" in discard
        literal = run_command("Write-Output 'Get-ChildItem -Force . -Force 2>/dev/null'")
        assert "stdout:\nGet-ChildItem -Force . -Force 2>/dev/null" in literal
