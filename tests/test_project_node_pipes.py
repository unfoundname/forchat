"""Unmodified Node APIs and diagnostic receipts through an actual project Worker."""
import json
import os
import shutil
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from forchat.isolation import ProjectIsolation
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build


pytestmark = pytest.mark.skipif(sys.platform != "win32" or not shutil.which("node"),
                                reason="requires Windows AppContainer and Node")


def worker_commands(tmp_path, commands):
    ws = RunWorkspace.at(tmp_path / "project")
    tools = build()
    wf = WorkflowDef.from_dict({
        "name": "pipe-replay", "entry": "tester", "limits": {"shared_workspace": True},
        "workers": {"tester": {"role": "Run the probes.", "tools": ["bash", "report"]}},
    }, tmp_path, known_tools=set(tools))
    sequence = [tool_chunks([("bash", arguments)]) for arguments in commands]
    sequence.append(tool_chunks([("report", {"verdict": "PASS", "summary": "Probe calls returned."})]))
    runtime = Runtime(wf, FakeProvider(sequence), tmp_path / "run", workspace=ws, external_tools=tools,
                      isolation=ProjectIsolation(network="none"))
    try:
        runtime.start("Offline project worker")
        results = [e["result"] for e in runtime.log.iter_events("tools")
                   if e.get("type") == "tool_result" and e.get("tool") == "bash"]
        recorded = [e["observations"] for e in runtime.log.query(type="command_observations")]
        assert recorded == [json.loads(s.split("@@COMMAND_OBSERVATIONS ")[1]) for s in results
                            if "@@COMMAND_OBSERVATIONS " in s]
        return results
    finally:
        runtime.log.close()


def test_worker_uses_default_node_pipes(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "build.mjs").write_text("""
import assert from 'node:assert/strict';
import {spawnSync, execFileSync, execSync} from 'node:child_process';
const node = process.execPath;
const bytes = Buffer.alloc(150000, 197);
const first = spawnSync(node, ['-e', "process.stdin.pipe(process.stdout);process.stderr.write('separate');process.exitCode=9"],
                        {input: bytes, maxBuffer: 1024*1024});
assert.equal(first.status, 9); assert.ok(first.stdout.equals(bytes)); assert.equal(first.stderr.toString(), 'separate');
assert.equal(execFileSync(node, ['-p', '6*7'], {encoding:'utf8'}).trim(), '42');
assert.equal(execSync('echo shell-ok', {encoding:'utf8'}).trim(), 'shell-ok');
assert.equal(spawnSync(node, ['-e','setInterval(()=>{},1000)'], {timeout:300}).error.code, 'ETIMEDOUT');
assert.equal(spawnSync(node, ['-e',"process.stdout.write(Buffer.alloc(100000))"], {maxBuffer:10}).error.code, 'ENOBUFS');
assert.equal(spawnSync('forchat-app-that-does-not-exist', []).error.code, 'ENOENT');
console.log('pipe-regression-ok');
""", encoding="utf-8")
    for result in worker_commands(tmp_path, [
        {"command": ["node", "build.mjs"], "timeout_seconds": 16},
        {"command": "cmd.exe /d /c node build.mjs", "timeout_seconds": 16},
    ]):
        assert "exit=0\n" in result and "pipe-regression-ok" in result, result[-1500:]


def test_pipe_spawn_error_does_not_dump_the_inlined_preload(tmp_path):
    preload = Path(__file__).resolve().parents[1] / "forchat/project_node_stdio.mjs"
    script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {ChildProcess, spawn} from 'node:child_process';
const launchError = Object.assign(new Error('spawn EACCES'), {
  code: 'EACCES', errno: -4092, syscall: 'spawn',
});
ChildProcess.prototype.spawn = () => {
  Error.captureStackTrace(launchError, ChildProcess.prototype.spawn);
  throw launchError;
};
await import('data:text/javascript;base64,' + fs.readFileSync(process.argv[1]).toString('base64'));
assert.throws(() => spawn('compiler.exe', ['-VERSION'], {stdio:['pipe','pipe','pipe']}), error => {
  assert.equal(error, launchError);
  assert.equal(error.code, 'EACCES');
  assert.equal(error.errno, -4092);
  assert.match(error.stack, /code=EACCES errno=-4092 syscall=spawn executable="compiler.exe"/);
  assert.doesNotMatch(error.stack, /data:text\/javascript/);
  return true;
});
"""
    env = {key: value for key, value in os.environ.items() if key.upper() != "NODE_OPTIONS"}
    result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script, str(preload)],
                            cwd=tmp_path, env=env, capture_output=True, timeout=10, encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stderr[-1500:]


def test_filtered_native_evidence_survives_powershell(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "compiler.cjs").write_text("console.log('src/unrelated.ts: error TS2304: missingName');process.exitCode=2;")
    shapes = [
        "node compiler.cjs --listFiles | Select-String contacts; node compiler.cjs | Measure-Object -Line",
        "node compiler.cjs | Select-String 'src/main/net'; node compiler.cjs | Measure-Object -Line",
        "$out=node compiler.cjs; $out | ForEach-Object { ($_ -split ':')[0] } | Sort-Object -Unique",
        "node compiler.cjs | Select-String 'pages/contacts'",
        "node compiler.cjs | Select-String 'pages/favorites'; 'total 1'",
        "node compiler.cjs | Select-String 'pages/favorites'; 'favorites_errors=0'",
        "node compiler.cjs | Select-String 'pages/setup|pages/call'; 'filtered done'",
    ]
    results = worker_commands(tmp_path, [{"command": script} for script in shapes])
    assert len(results) == len(shapes)
    for result in results:
        assert "exit=2\n" in result
        facts = json.loads(result.split("@@COMMAND_OBSERVATIONS ")[1])
        children = [row for row in facts if row.get("source") == "node"]
        assert children and all(row["exit"] == 2 and "error TS2304" in row["diagnostic"] for row in children)
        assert next(row for row in facts if row.get("source") == "command")["outer_exit"] == 2


def test_powershell_decodes_filtered_native_output_as_utf8(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    diagnostic = "失败诊断：保留中文和箭头 ❯。"
    (project / "compiler.cjs").write_text(
        f"console.error({json.dumps(diagnostic, ensure_ascii=False)});process.exitCode=7;",
        encoding="utf-8",
    )
    receipt, = worker_commands(tmp_path, [
        {"command": "node compiler.cjs 2>&1 | Select-Object -Last 1"},
    ])
    displayed = receipt.partition("@@COMMAND_OBSERVATIONS ")[0]
    assert "exit=7\n" in displayed and diagnostic in displayed, displayed
    assert "\ufffd" not in displayed, displayed


def test_failed_capture_and_packaging_witness(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.asar").write_bytes(b"previous build")
    shots = {"command": [sys.executable, "-c", "import sys;print('capture failed',file=sys.stderr);sys.exit(21)"],
             "output_contains": "written", "observe_outputs": ["shot.png"]}
    pack = {"command": "node -e \"console.error('error: packaging stopped');process.exitCode=1\" | Select-String 'success'",
            "observe_outputs": ["app.asar"]}
    shot, archive = worker_commands(tmp_path, [shots, pack])
    assert "exit=21\n" in shot and "首个非空行：capture failed" in shot
    fact, = [f for f in json.loads(shot.split("@@COMMAND_OBSERVATIONS ")[1]) if "path" in f]
    assert fact["before"] == fact["after"] == {"state": "missing"}
    facts = json.loads(archive.split("@@COMMAND_OBSERVATIONS ")[1])
    file = next(f for f in facts if f.get("path") == "app.asar")
    assert file["before"] == file["after"] and len(file["after"]["sha256"]) == 64
    assert any(f.get("exit") == 1 and "packaging stopped" in f["diagnostic"] for f in facts)


def test_concurrent_jobs_share_only_their_own_temporary_drive(tmp_path):
    from pathlib import Path
    from forchat.sandbox_project_drive import project_drive

    left, right = tmp_path / "left", tmp_path / "right"
    left.mkdir()
    right.mkdir()
    (left / "marker").write_text("left")
    (right / "marker").write_text("right")
    with project_drive(left) as first:
        assert first
        with project_drive(left) as same, project_drive(right) as other:
            assert same == first and other and other != first
            assert (Path(same) / "marker").read_text() == "left"
            assert (Path(other) / "marker").read_text() == "right"
        assert (Path(first) / "marker").is_file()
    assert not (Path(first) / "marker").exists()


def test_worker_node_can_enumerate_project_root_for_vitest(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "vitest.config.ts").write_text("export default {}")
    if executable := os.environ.get("FORCHAT_TEST_MANAGED_NODE"):
        runtime = project / "node_modules/.forchat-runtime"
        runtime.mkdir(parents=True)
        shutil.copyfile(Path(executable), runtime / "node.exe")
        (runtime / "inputs.sha256").touch()
    script = """
import assert from 'node:assert/strict';
import { readdirSync } from 'node:fs';
import { readdir } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
const root = dirname(resolve('vitest.config.ts'));
assert.ok(process.env.FORCHAT_NODE_PROJECT_DRIVE);
assert.ok(readdirSync(root).includes('vitest.config.ts'));
assert.ok((await readdir(root)).includes('vitest.config.ts'));
console.log('project-root-ok');
"""
    receipt, = worker_commands(tmp_path, [{"command": ["node", "--input-type=module", "-e", script]}])
    assert "exit=0\n" in receipt and "project-root-ok" in receipt, receipt


def test_managed_node_resolves_local_esm_without_enlarging_the_sandbox(tmp_path, monkeypatch):
    from forchat import subproc

    project = tmp_path / "project"
    checks = project / "checks"
    checks.mkdir(parents=True)
    runtime = project / "node_modules/.forchat-runtime"
    runtime.mkdir(parents=True)
    bundled = Path(sys.base_prefix).parent / "node/bin/node.exe"
    source = os.environ.get("FORCHAT_TEST_MANAGED_NODE") or (bundled if bundled.is_file() else shutil.which("node"))
    node = runtime / "node.exe"
    shutil.copyfile(source, node)
    digest = sha256(node.read_bytes()).hexdigest()
    (runtime / "inputs.sha256").touch()
    ungranted = tmp_path / "ungranted.mjs"
    ungranted.write_text("console.log('ungranted-source-ran');", encoding="utf8")
    (checks / "dependency.mjs").write_text("export const marker = 'local-import-ok';", encoding="utf8")
    (checks / "entry.mjs").write_text(
        "import {marker} from './dependency.mjs';\nconsole.log(marker);", encoding="utf8",
    )
    (checks / "escape.mjs").write_text(f"import {json.dumps(ungranted.as_uri())};", encoding="utf8")

    attempts = []
    launch = subproc.run

    def record(argv, **kwargs):
        if Path(argv[0]) == node:
            attempts.append(argv[1:])
        return launch(argv, **kwargs)

    monkeypatch.setattr(subproc, "run", record)
    read, imported_escape, direct_escape, explicit = worker_commands(tmp_path, [
        {"command": ["node", "checks/entry.mjs"]},
        {"command": ["node", "checks/escape.mjs"]},
        {"command": ["node", str(ungranted)]},
        {"command": ["node", "--no-preserve-symlinks", "checks/entry.mjs"]},
    ])
    assert "exit=0\n" in read and "local-import-ok" in read, read
    assert "exit=1\n" in imported_escape and "ungranted-source-ran" not in imported_escape, imported_escape
    assert "exit=1\n" in direct_escape and "ungranted-source-ran" not in direct_escape, direct_escape
    assert "exit=" in explicit
    assert attempts == [
        ["--preserve-symlinks", "checks/entry.mjs"],
        ["--preserve-symlinks", "checks/escape.mjs"],
        [str(ungranted)],
        ["--no-preserve-symlinks", "checks/entry.mjs"],
    ]
    assert sha256(node.read_bytes()).hexdigest() == digest
