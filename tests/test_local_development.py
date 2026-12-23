"""Exercise the actual project command boundary with a single local Worker."""
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request

import pytest

from forchat import exec as exec_mod
from forchat.isolation import LocalDevelopment
from forchat.primitives import EventLog, Runtime, RunWorkspace, WorkflowDef
from forchat.project_tasks import ProjectTasks
from forchat.providers import FakeProvider, tool_chunks
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.tool_bridge import build


def project_commands(tmp_path, commands, *, isolation=None):
    project = tmp_path / "local project"
    (project / "src").mkdir(parents=True, exist_ok=True)
    package = tmp_path / "local-test"
    package.mkdir()
    (package / "workflow.json").write_text(json.dumps({
        "name": "local-test", "entry": "dev",
        "workers": {"dev": {"role": "Develop and report.", "tools": ["bash", "report"]}},
    }), encoding="utf-8")
    steps = iter(commands)
    receipts = []

    def respond(messages):
        if messages[-1].get("role") == "tool":
            receipts.append(messages[-1]["content"])
        step = next(steps, None)
        if step is None:
            return tool_chunks([("report", {"verdict": "PASS", "summary": "Commands finished."})])
        if isinstance(step, str):
            chunks = tool_chunks([("bash", {})])
            chunks[1]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = step
            return chunks
        return tool_chunks([("bash", step)])

    manager = RunManager(tmp_path / ".runs", tmp_path, lambda: FakeProvider(respond),
                         external_tools_factory=build, isolation=isolation)
    store = SessionStore(tmp_path / ".sessions")
    tasks = ProjectTasks(manager, store)
    project_id = store.create_project("Development")["id"]
    tasks.bind(project_id, str(project))
    run = tasks.submit(project_id, "Build the project", workflow_id="local-test", base_mode="working-directory")
    deadline = time.monotonic() + 35
    while manager.status(run["id"])["alive"]:
        if time.monotonic() > deadline:
            manager.stop(run["id"])
            pytest.fail("Worker timed out")
        time.sleep(0.05)
    assert len(receipts) == len(commands), receipts
    return receipts


def test_serialized_argv_and_expected_rejection_have_the_same_receipt_in_a_leaf(tmp_path):
    from forchat.command_result import shell_receipt

    argv = ["node", "-e", "console.log('saw bad input: ' + process.argv[1])", "two words"]
    bad = ["node", "-e", "console.error('bad input'); process.exit(3)"]
    if not shutil.which("node"):
        pytest.skip("Node needed")
    commands = [{"command": json.dumps(argv)},
                {"command": json.dumps(bad), "expected_exit": 3, "expected_diagnostic": "bad input"}]
    results = project_commands(tmp_path, commands)
    assert "saw bad input: two words" in results[0] and "符合预期" in results[1]
    run = next((tmp_path / ".runs").glob("*/tools.jsonl")).parent
    events = [e for e in EventLog.iter_existing(run, "tools") if e["tool"] == "bash"]
    receipts = [e for e in events if e["type"] == "tool_result"]
    assert [(r["passed"], r["exit_code"]) for r in receipts] == [(True, 0), (True, 3)]
    assert shell_receipt(json.dumps(argv), receipts[0])["exitCode"] == 0
    assert shell_receipt(json.dumps(bad), receipts[0]) is None
    assert shell_receipt(argv, {"result": "unrelated\n" + receipts[0]["result"]}) is None


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_inspection_shorthands_work_in_a_pipeline_without_rewriting_user_text(tmp_path):
    tree = tmp_path / "local project"
    for folder in ("src", "other"):
        (tree / folder).mkdir(parents=True)
        (tree / folder / f"{folder}.ts").write_text("export const VALUE = 3\n")
    replies = project_commands(tmp_path, [
        {"command": "pwd; ls -la; ls src other"},
        {"command": "Get-ChildItem src -Name | head -1"},
        {"command": "Select-String -Path src -Include *.ts,*.tsx -Recurse -Pattern 'VALUE' | ForEach-Object { $_.Line }"},
        {"command": "Write-Output 'ls -la; ls src other | head -1'"},
        {"command": "ls missing-directory"},
        {"command": "ls src 2>$null; ls src other 2>$null"},
    ])
    assert all("exit=0" in text for text in replies[:4]), replies
    assert "other.ts" in replies[0] and "src.ts" in replies[0] and "src.ts" in replies[1]
    assert "export const VALUE = 3" in replies[2]
    assert "ls -la; ls src other | head -1" in replies[3]
    assert "exit=0" not in replies[4]
    assert "exit=0" in replies[5] and "other.ts" in replies[5]


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_cmd_drive_change_prefix_targets_only_the_leading_absolute_path(tmp_path):
    tree = tmp_path/"local project"
    sub = tree/"another folder"
    sub.mkdir(parents=True)
    out = project_commands(tmp_path, [
        {"command":f'cd /d "{sub}"; Get-Location'},
        {"command":"(Get-Location).ProviderPath"},
        {"command":r"Write-Output 'cd /d D:\data'"},
    ])
    assert "exit=0" in out[0] and str(sub) in out[1]
    assert r"cd /d D:\data" in out[2]


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_only_unambiguous_readonly_malformed_shell_arguments_can_be_recovered(tmp_path):
    ok, unsafe, partial = project_commands(tmp_path, [
        '{"command": python --version; echo "---"; Get-ChildItem -Force | Select-Object Name,Length, "cwd": "."}',
        '{"command": Set-Content data.txt hello, "cwd": "."}',
        '{"command": git status --short, "cwd": ".',
    ])
    assert "exit=0" in ok and "Python 3." in ok and "src" in ok
    assert "JSON" in unsafe and "JSON" in partial
    assert not (tmp_path / "local project/data.txt").exists()


def test_worker_distinguishes_expected_cli_rejection_from_other_errors(tmp_path):
    script = tmp_path / "local project" / "validate.py"
    script.parent.mkdir()
    script.write_text("import sys\nprint('bad time', file=sys.stderr)\nraise SystemExit(2)\n", encoding="utf8")
    base = {"command": ["python", "validate.py"]}
    probe = dict(base, expected_exit=2, expected_diagnostic="bad time")
    good, unrelated, unexpected, plain, missing = project_commands(tmp_path, [
        probe, dict(probe, expected_diagnostic="missing time"), dict(probe, expected_exit=1),
        base, dict(base, expected_exit=2),
    ])
    assert "exit=2" in good and "符合预期" in good
    assert all("负测未通过" in reply for reply in (unrelated, unexpected))
    assert "exit=2" in plain and "符合预期" not in plain
    assert "expected_diagnostic" in missing and "cwd=" not in missing
    root = next((tmp_path / ".runs").glob("*/tools.jsonl")).parent
    results = [e for e in EventLog.iter_existing(root, "tools")
               if e["type"] == "tool_result" and e.get("tool") == "bash"]
    assert [e["passed"] for e in results] == [True, False, False, False, False]
    assert results[0]["exit_code"] == results[0]["expected_exit"] == 2
    assert [e["tool_execution"] for e in results] == ["ok", "ok", "ok", "ok", "invalid"]
    assert [e["action_result"] for e in results] == [
        "expected_negative", "command_failed", "command_failed", "command_failed", "invalid",
    ]


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_local_development_uses_the_real_project_path_and_native_toolchain(tmp_path, monkeypatch):
    monkeypatch.setenv("FC_TEST_API_KEY", "do-not-forward")
    for name in ("NODE_OPTIONS", "PNPM_MAX_WORKERS", "FORCHAT_MEMORY_MB"):
        monkeypatch.delenv(name, raising=False)
    out, = project_commands(tmp_path, [{"command": (
        'Write-Output "cwd=$((Get-Location).ProviderPath)"; '
        'Write-Output "sandbox=$env:FORCHAT_SANDBOX;mode=$env:FORCHAT_SANDBOX_MODE;'
        'workers=$env:PNPM_MAX_WORKERS;secret=$env:FC_TEST_API_KEY"'
    )}])
    assert f"cwd={tmp_path / 'local project'}" in out.split("stdout:")[-1], out[:400]
    assert "sandbox=acl;mode=local-write;workers=;secret=" in out, out[:400]
    assert "do-not-forward" not in out


@pytest.mark.skipif(os.name != "nt", reason="Windows project isolation")
def test_explicit_offline_policy_stays_offline_in_a_bound_project(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_DEFAULT_NETWORK", "none")
    out, = project_commands(tmp_path, [{"command": 'Write-Output "$env:FORCHAT_SANDBOX/$env:FORCHAT_SANDBOX_NETWORK"'}])
    assert "appcontainer/none" in out.split("stdout:")[-1], out[:350]


@pytest.mark.skipif(os.name != "nt" or not shutil.which("node"), reason="Windows and Node")
def test_native_timeout_does_not_reset_worker_and_argv_failure_reaches_model(tmp_path):
    first, timed, failed, last = project_commands(tmp_path, [
        {"command": "$workerPid=$PID; $env:BUILD_TEST='same-process'; Set-Location src"},
        {"command": ["node", "-e", "setInterval(()=>{},5000)"], "timeout_seconds": 1},
        {"command": ["node", "-e", "console.error('intentional-test-error');process.exit(17)"]},
        {"command": "if($PID -ne $workerPid){throw 'shell reset'}; Write-Output $env:BUILD_TEST; Get-Location"},
    ])
    assert "exit=0" in first
    assert "命令超时" in timed
    assert "exit=17" in failed and "intentional-test-error" in failed
    observations = json.loads(failed.partition("@@COMMAND_OBSERVATIONS ")[2])
    assert any(row.get("outer_exit") == 17 and row.get("stderr_lines") for row in observations)
    assert "exit=0" in last and "same-process" in last and str(tmp_path / "local project/src") in last


@pytest.mark.skipif(os.name != "nt" or not shutil.which("node"), reason="Windows and Node")
def test_local_argv_uses_worker_directory_environment_and_literal_arguments(tmp_path):
    value = "don't expand $env:USERNAME or ; & |"
    setup, direct, after = project_commands(tmp_path, [
        {"command": "Set-Location src; $env:FC_LOCAL_NOTE='hello 本地'; $originalWorkerPid=$PID"},
        {"command": [shutil.which("node"), "-e",
                     "console.log(process.cwd(),process.env.FC_LOCAL_NOTE,process.argv[1])", value],
         "shell": False},
        {"command": "if ($originalWorkerPid -ne $PID) { throw 'shell changed' }; Write-Output $env:FC_LOCAL_NOTE"},
    ])
    assert "exit=0" in setup
    assert "exit=0" in direct, direct[:300]
    assert f"{tmp_path / 'local project/src'} hello 本地 {value}" in direct.split('stdout:')[-1]
    assert "exit=0" in after and "hello 本地" in after.split("stdout:")[-1]


@pytest.mark.skipif(os.name != "nt", reason="Windows application lookup")
def test_worker_python_launcher_fallback_when_py_is_missing(tmp_path, monkeypatch):
    path = [p for p in os.get_exec_path() if p and not shutil.which("py", path=p)]
    monkeypatch.setenv("PATH", os.pathsep.join(path))
    text, direct, listing, unsupported = project_commands(tmp_path, [
        {"command": 'py -3 --version; Write-Output "done"'},
        {"command": ["py", "-3", "-c", "print('OK')"]},
        {"command": "py -0p 2>&1 | Out-String"},
        {"command": "py -2 --version"},
    ])
    assert "exit=0" in text and "Python 3." in text and "done" in text, text
    assert "exit=0" in direct and "OK" in direct.partition("stdout:")[2], direct
    assert "exit=0" in listing and "python.exe" in listing.lower(), listing
    assert "exit=0" not in unsupported


@pytest.mark.skipif(os.name != "nt", reason="Windows application lookup")
@pytest.mark.parametrize("store_alias", [False, True])
def test_local_python_entry_matches_shell_and_respects_activated_environment(tmp_path, monkeypatch, store_alias):
    from forchat.tools import _windows_python

    # Use a harmless stand-in. No Store activation, even when testing a regression.
    stub = tmp_path / "python.cmd"
    if store_alias:
        stub.write_text("@exit /b 77\n", encoding="ascii")
        monkeypatch.setattr(_windows_python, "_store_stub", lambda exe: os.path.samefile(exe, stub))
    path = [part for part in os.get_exec_path() if part and not shutil.which("python", path=part)]
    monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path), *path]))
    project = tmp_path / "local project" / "src"
    project.mkdir(parents=True)
    (project / "python.cmd").write_text("@echo project-interpreter\n", encoding="ascii")
    (project / "identify.py").write_text("import sys\nprint(sys.executable)\n", encoding="utf8")
    text, argv, activate, configured = project_commands(tmp_path, [
        {"command": "python src/identify.py"},
        {"command": ["python", "src/identify.py"]},
        {"command": "$env:PATH = (Resolve-Path src).ProviderPath + ';' + $env:PATH"},
        {"command": ["python", "src/identify.py"]},
    ])
    for output in (text, argv):
        assert "exit=0" in output and sys.executable.lower() in output.lower(), output[:430]
    assert "exit=0" in activate
    assert "exit=0" in configured and "project-interpreter" in configured, configured[:430]


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_local_child_reading_stdin_never_consumes_the_next_worker_command(tmp_path):
    project = tmp_path / "local project"
    project.mkdir()
    (project / "reader.py").write_text(
        "from pathlib import Path\nimport sys\n"
        "data = sys.stdin.readline() if sys.stdin else ''\n"
        "Path('input.txt').write_text('unexpected data' if data else 'EOF')\n", encoding="utf8")
    start, follow_up, piped = project_commands(tmp_path, [
        {"command": "$env:PREVIOUS_CALL='kept'; "
                    "Start-Process -FilePath $env:FORCHAT_PYTHON -ArgumentList reader.py -NoNewWindow -Wait",
         "timeout_seconds": 4},
        {"command": "Write-Output $env:PREVIOUS_CALL", "timeout_seconds": 2},
        {"command": "'from-pipe' | python -c 'import sys; print(sys.stdin.readline())'"},
    ])
    assert "exit=0" in start, start[:360]
    assert (project / "input.txt").read_text() == "EOF"
    assert "exit=0" in follow_up and "kept" in follow_up
    assert "exit=0" in piped and "from-pipe" in piped.split("stdout:")[-1]


@pytest.mark.skipif(os.name != "nt" or not shutil.which("powershell.exe"), reason="Windows PowerShell 5.1")
def test_native_stderr_does_not_turn_a_successful_exit_into_a_failure(tmp_path, monkeypatch):
    path = [p for p in os.get_exec_path() if p and not shutil.which("pwsh", path=p)]
    monkeypatch.setenv("PATH", os.pathsep.join(path))
    project = tmp_path / "local project"
    project.mkdir()
    (project / "progress.py").write_text(
        "import sys\nprint('starting',file=sys.stderr)\nprint('note',file=sys.stderr)\n"
        "print('complete')\nraise SystemExit(int(sys.argv[1]))\n", encoding="utf8")
    commands = [["python", "progress.py", "0"], "python progress.py 0", ["python", "progress.py", "23"],
                "python progress.py 0; Write-Error 'failed after build'", "Write-Error 'failed next command'"]
    results = project_commands(tmp_path, [{"command": command} for command in commands])
    assert [next(row for row in result.splitlines() if row.startswith("exit=")) for result in results] == [
        "exit=0", "exit=0", "exit=23", "exit=1", "exit=1"]
    assert all("complete" in result and "note" in result for result in results[:4])
    assert "failed after build" in results[3] and "failed next command" in results[4]


@pytest.mark.skipif(os.name != "nt" or not shutil.which("node"), reason="Windows and Node")
def test_preview_survives_a_foreground_timeout_then_stops_with_the_worker(tmp_path):
    directory = tmp_path / "local project/src"
    directory.mkdir(parents=True)
    (directory / "server.cjs").write_text(
        "const server=require('http').createServer((_,res)=>res.writeHead(200,{'Content-Type':'text/plain'}).end('preview: '+process.env.PREVIEW_ID));\n"
        "server.listen(0,'127.0.0.1',()=>require('fs').writeFileSync('port.txt',String(server.address().port)))\n",
        encoding="utf-8",
    )
    start, before, timed, after = project_commands(tmp_path, [
        {"command": "Set-Location src; $env:PREVIEW_ID='first'; "
                    "$child=Start-Process node -ArgumentList server.cjs -PassThru "
                    "-RedirectStandardOutput preview.log -RedirectStandardError error.log"},
        {"command": "$by=(Get-Date).AddSeconds(5); "
                    "while(!(Test-Path port.txt) -and (Get-Date) -lt $by){Start-Sleep -Milliseconds 50}; "
                    "$url='http://127.0.0.1:'+(Get-Content port.txt -Raw -ErrorAction Stop); "
                    "(Invoke-WebRequest $url -UseBasicParsing).Content"},
        {"command": "Start-Sleep -Seconds 8", "timeout_seconds": 1},
        {"command": "if($child.HasExited -or !(Test-Path port.txt) -or $env:PREVIEW_ID -ne 'first'){throw 'state lost'}; "
                    "(Invoke-WebRequest $url -UseBasicParsing).Content"},
    ])
    assert "exit=0" in start and "preview: first" in before
    assert "命令超时" in timed
    assert "exit=0" in after and "preview: first" in after, after[:400]
    port = int((directory / "port.txt").read_text())
    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2)


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_local_subprocess_uses_the_same_native_shell(tmp_path, monkeypatch):
    tools = build()
    definition = WorkflowDef.from_dict({
        "name": "terminal", "entry": "lead", "limits": {"shared_workspace": True},
        "workers": {
            "lead": {"role": "Delegate", "tools": ["spawn", "report"], "can_spawn": ["dev"]},
            "dev": {"role": "Check terminal", "tools": ["bash", "report"]},
        },
    }, tmp_path, known_tools=set(tools))
    script = tmp_path / "script.json"
    script.write_text(json.dumps([
        tool_chunks([("bash", {"command": "Write-Output ('backend=' + $env:FORCHAT_SANDBOX)"})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "Terminal checked"})]),
    ]), encoding="utf8")
    monkeypatch.setenv("FORCHAT_CHILD_SCRIPT", str(script))
    parent = FakeProvider([
        tool_chunks([("spawn", {"template": "dev", "task": "Inspect shell", "wait": True})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "Done"})]),
    ])
    runtime = Runtime(definition, parent, tmp_path / "run", process_workers=True, spawn_process=exec_mod.spawn,
                      isolation=LocalDevelopment(), workspace=RunWorkspace.at(tmp_path / "project"),
                      external_tools=tools)
    try:
        runtime.start("Verify local execution")
        receipt, = [e for e in runtime.log.iter_events("tools")
                    if e["type"] == "tool_result" and e["tool"] == "bash"]
        assert ("backend=acl" if os.name == "nt" else "backend=none") in receipt["result"]
    finally:
        runtime.log.close()
