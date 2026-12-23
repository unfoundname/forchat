"""Windows AppContainer network-isolation self-check."""
from __future__ import annotations

import socket
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat.primitives import IsolationPolicy
from forchat.subproc import run as run_process


def test_appcontainer_blocks_network() -> None:
    if sys.platform != "win32":
        return
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def serve() -> None:
        try:
            listener.settimeout(5)
            conn, _ = listener.accept()
            conn.close()
        except OSError:
            pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    script = (
        "import socket,sys\n"
        f"try:\n"
        f"    socket.create_connection(('127.0.0.1', {port}), timeout=1)\n"
        "except OSError:\n"
        "    print('BLOCKED')\n"
        "    sys.exit(0)\n"
        "print('CONNECTED')\n"
        "sys.exit(3)\n"
    )
    policy = IsolationPolicy(network="none")
    try:
        result = run_process(
            [sys.executable, "-c", script],
            cwd=tmpdir(),
            timeout=60,
            isolation=policy,
        )
        assert "BLOCKED" in result.stdout, (result.returncode, result.stdout, result.stderr)
        assert result.returncode == 0
    finally:
        listener.close()


def test_appcontainer_runs_python() -> None:
    if sys.platform != "win32":
        return
    result = run_process(
        [sys.executable, "-c", "print('APP-CONTAINER-OK')"],
        cwd=tmpdir(),
        timeout=60,
        isolation=IsolationPolicy(network="none"),
    )
    assert result.returncode == 0
    assert "APP-CONTAINER-OK" in result.stdout


def test_appcontainer_grants_each_runtime_root() -> None:
    """Reusing a profile must grant the current interpreter's runtime root."""
    if sys.platform != "win32":
        return
    from forchat import exec as exec_mod
    from forchat.env_scrub import clean_environ

    # Prime any launcher cache using the real interpreter first. The second
    # interpreter has a private runtime directory that no prior grant covers.
    test_appcontainer_runs_python()
    workspace, runtime = tmpdir(), tmpdir()
    (runtime / "runtime.txt").write_text("RUNTIME-READ-OK", encoding="utf-8")
    code = (
        "import os,sys\nfrom pathlib import Path\n"
        "from forchat.sandbox_appcontainer import spawn_confined\n"
        f"sys.base_prefix = {str(runtime)!r}\n"
        "raise SystemExit(spawn_confined("
        f"[os.environ['COMSPEC'], '/c', 'type', {str(runtime / 'runtime.txt')!r}], "
        f"Path({str(workspace)!r})))\n"
    )
    env = clean_environ()
    env.pop("FORCHAT_SANDBOX_READ_ROOTS", None)
    result = exec_mod.run_simple([sys.executable, "-c", code],
                                 cwd=Path(__file__).resolve().parents[1], env=env, timeout=60)

    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert "RUNTIME-READ-OK" in result.stdout, result


def test_appcontainer_cannot_write_runtime() -> None:
    if sys.platform != "win32":
        return
    import uuid

    target = Path(sys.base_prefix) / f"forchat-runtime-probe-{uuid.uuid4().hex}.txt"
    script = (
        "from pathlib import Path\n"
        f"p=Path({str(target)!r})\n"
        "try:\n    p.write_text('unexpected', encoding='utf-8')\n"
        "except OSError:\n    print('RUNTIME-WRITE-BLOCKED')\n"
        "else:\n    p.unlink()\n    raise SystemExit(3)\n"
    )
    try:
        result = run_process([sys.executable, "-c", script], cwd=tmpdir(), timeout=60,
                             isolation=IsolationPolicy(network="none"))
        assert result.returncode == 0, result
        assert "RUNTIME-WRITE-BLOCKED" in result.stdout, result
    finally:
        target.unlink(missing_ok=True)


def main() -> int:
    return run("AppContainer 网络隔离自检", [
        ("AppContainer 内 Python 可运行", test_appcontainer_runs_python),
        ("AppContainer 阻断网络", test_appcontainer_blocks_network),
        ("AppContainer 授权当前 runtime 根", test_appcontainer_grants_each_runtime_root),
        ("AppContainer 不可写 runtime", test_appcontainer_cannot_write_runtime),
    ])


if __name__ == "__main__":
    raise SystemExit(main())


def test_project_shell_reads_its_brief_and_denies_host_and_sibling(tmp_path):
    if sys.platform != "win32":
        return
    from forchat.isolation import ProjectIsolation, isolation_scope, workspace_scope
    from forchat.tools.run_command import run_command

    first, second = tmp_path / "first", tmp_path / "second"
    host = Path(__file__).resolve().parents[1] / "CONTEXT.md"
    for target in (first, second):
        (target / "sub").mkdir(parents=True)
        (target / "brief.txt").write_text("own brief", encoding="utf-8")
        with workspace_scope(target), isolation_scope(ProjectIsolation()):
            assert "own brief" in run_command("Get-Content ../brief.txt", cwd="sub").split("stdout:")[-1]
    with workspace_scope(second), isolation_scope(ProjectIsolation()):
        for outside in [host, first / "brief.txt"]:
            probe = run_command([sys.executable, "-c", f"open({str(outside)!r}, 'rb').read(1)"])
            assert "PermissionError" in probe and "exit=1" in probe


def test_project_node_can_import_a_file_without_ancestor_access(tmp_path, monkeypatch):
    import shutil

    import pytest

    from forchat.isolation import ProjectIsolation, isolation_scope, workspace_scope
    from forchat.tools.run_command import run_command

    if sys.platform != "win32" or not shutil.which("node"):
        pytest.skip("requires Windows and Node")
    monkeypatch.delenv("NODE_OPTIONS", raising=False)
    project = tmp_path / "candidate"
    project.mkdir()
    (project / "entry.mjs").write_text("import { value } from './dep.mjs'; console.log(value)", encoding="utf-8")
    (project / "dep.mjs").write_text("export const value = 'import-ok'", encoding="utf-8")
    with workspace_scope(project), isolation_scope(ProjectIsolation(network="none")):
        result = run_command(["node", "entry.mjs"])
    assert "exit=0" in result and "stdout:\nimport-ok" in result
