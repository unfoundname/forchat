"""受限子进程自检：超时、脱敏环境、内存上限（尽力而为）。"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat import exec as exec_mod
from forchat import subproc
from forchat.isolation import memory_scope


def test_timeout_raises() -> None:
    work = tmpdir()
    script = work / "sleep.py"
    script.write_text("import time\ntime.sleep(5)\n", encoding="utf-8")
    started = time.time()
    try:
        subproc.run([sys.executable, str(script)], cwd=work, timeout=1)
    except subprocess.TimeoutExpired:
        pass
    else:
        raise AssertionError("应当在超时后抛 TimeoutExpired")
    assert time.time() - started < 4


def test_env_is_scrubbed() -> None:
    work = tmpdir()
    script = work / "env.py"
    script.write_text(
        "import os\nprint(os.environ.get('DEEPSEEK_API_KEY', 'missing'))\n", encoding="utf-8"
    )
    old = os.environ.get("DEEPSEEK_API_KEY")
    os.environ["DEEPSEEK_API_KEY"] = "should-not-leak"
    try:
        proc = subproc.run([sys.executable, str(script)], cwd=work, timeout=10)
    finally:
        if old is None:
            os.environ.pop("DEEPSEEK_API_KEY", None)
        else:
            os.environ["DEEPSEEK_API_KEY"] = old
    assert proc.returncode == 0, proc.stderr
    assert "missing" in proc.stdout


def test_background_command_keeps_output_without_a_console() -> None:
    if sys.platform != "win32":
        return
    script = """import ctypes
get_window = ctypes.windll.kernel32.GetConsoleWindow
get_window.restype = ctypes.c_void_p
print(bool(get_window()))
"""
    proc = subproc.run([sys.executable, "-c", script], cwd=tmpdir(), timeout=10)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "False", proc.stdout


def test_explicit_windows_console_modes_are_preserved() -> None:
    if sys.platform != "win32":
        return
    group = subprocess.CREATE_NEW_PROCESS_GROUP
    with patch.object(subprocess, "Popen") as popen:
        exec_mod.spawn([sys.executable], creationflags=group)
        assert popen.call_args.kwargs["creationflags"] == group | subprocess.CREATE_NO_WINDOW
        for mode in (subprocess.CREATE_NEW_CONSOLE, subprocess.DETACHED_PROCESS):
            flags = group | mode
            exec_mod.spawn([sys.executable], creationflags=flags)
            assert popen.call_args.kwargs["creationflags"] == flags


def test_python_import_does_not_add_unrequested_workspace_files() -> None:
    work = tmpdir()
    (work / "sample_module.py").write_text("VALUE = 42\n", encoding="utf-8")
    env = {key: value for key, value in os.environ.items()
           if key not in {"PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX"}}
    proc = subproc.run([sys.executable, "-c", "import sample_module; print(sample_module.VALUE)"],
                       cwd=work, timeout=10, env=env)
    assert proc.returncode == 0 and proc.stdout.strip() == "42", proc.stderr
    assert not (work / "__pycache__").exists()


def test_memory_limit_best_effort() -> None:
    """申请远超上限的内存：进程应失败（Job Object 杀或 MemoryError）。"""
    work = tmpdir()
    script = work / "hog.py"
    script.write_text(
        "data = bytearray(800 * 1024 * 1024)\nprint(len(data))\n", encoding="utf-8"
    )
    proc = subproc.run([sys.executable, str(script)], cwd=work, timeout=30, memory_mb=128)
    assert proc.returncode != 0 or "MemoryError" in (proc.stderr or ""), (
        proc.returncode,
        (proc.stderr or "")[:200],
    )


def test_cancel_kills_running_tool_process() -> None:
    """worker 被 stop 时，正在跑的工具子进程被直接 kill。"""
    import threading

    work = tmpdir()
    script = work / "sleep.py"
    script.write_text("import time\ntime.sleep(10)\n", encoding="utf-8")

    outcome: dict = {}

    def runner() -> None:
        from forchat import subproc as sub

        with sub.worker_context("w1"):
            try:
                sub.run([sys.executable, str(script)], cwd=work, timeout=30)
            except sub.Cancelled:
                outcome["cancelled"] = True

    thread = threading.Thread(target=runner)
    thread.start()
    time.sleep(0.4)
    killed = subproc.cancel_worker("w1")
    thread.join(timeout=5)

    assert not thread.is_alive()
    assert outcome.get("cancelled") is True
    assert killed >= 1


def test_interrupt_kills_process_before_returning_control() -> None:
    """An interrupted checker must stop before its caller archives the workspace."""
    work = tmpdir()
    script = work / "checker.py"
    script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    communicate = subprocess.Popen.communicate
    processes: list[subprocess.Popen] = []

    def interrupt_once(proc, *args, **kwargs):
        if not processes:
            processes.append(proc)
            raise KeyboardInterrupt("checker interrupted")
        return communicate(proc, *args, **kwargs)

    try:
        with patch.object(subprocess.Popen, "communicate", interrupt_once):
            try:
                subproc.run([sys.executable, str(script)], cwd=work, timeout=60)
            except KeyboardInterrupt as exc:
                assert str(exc) == "checker interrupted"
            else:
                raise AssertionError("the interrupt must propagate")
        assert processes and processes[0].poll() is not None, (
            "the checker is still running after KeyboardInterrupt"
        )
    finally:
        for proc in processes:
            exec_mod.kill_tree(proc)
            proc.communicate(timeout=5)
            exec_mod.release(proc)


def test_force_stop_calls_process_canceller() -> None:
    """Runtime.force_stop 要把取消传给工具子进程。"""
    from _support import MINIMAL, tmpdir

    from forchat.primitives import Runtime, WorkflowDef
    from forchat.primitives.types import WorkerInstance
    from forchat.providers import FakeProvider

    calls: list[str] = []
    workflow = WorkflowDef.load(MINIMAL)
    runtime = Runtime(workflow, FakeProvider([]), tmpdir(), cancel_processes=calls.append)
    worker = WorkerInstance(id="n001-root", template="root", task="t", status="running")
    runtime.workers[worker.id] = worker

    runtime.force_stop(worker.id)
    assert calls == [worker.id]


def test_memory_quota_fails_closed() -> None:
    if sys.platform != "win32":
        return
    from forchat import exec as exec_mod

    work = tmpdir()
    with patch("forchat.exec._windows_memory_job",
               side_effect=exec_mod.MemoryQuotaError("simulated")):
        try:
            subproc.run([sys.executable, "-c", "print(1)"], cwd=work,
                        timeout=10, memory_mb=64)
        except subproc.SandboxUnavailable:
            return
    raise AssertionError("memory quota install failure must fail closed")


def test_memory_scope_is_applied() -> None:
    work = tmpdir()
    script = work / "hog2.py"
    script.write_text("data = bytearray(128 * 1024 * 1024)\nprint(len(data))\n", encoding="utf-8")
    with memory_scope(64):
        proc = subproc.run([sys.executable, str(script)], cwd=work, timeout=30)
    assert proc.returncode != 0 or "MemoryError" in (proc.stderr or ""), (
        proc.returncode, (proc.stderr or "")[:200]
    )


def main() -> int:
    checks = [
        ("超时", test_timeout_raises),
        ("环境脱敏", test_env_is_scrubbed),
        ("后台命令保留输出且不创建控制台", test_background_command_keeps_output_without_a_console),
        ("保留显式 Windows 控制台模式", test_explicit_windows_console_modes_are_preserved),
        ("内存上限（best-effort）", test_memory_limit_best_effort),
        ("内存配额安装失败 fail-closed", test_memory_quota_fails_closed),
        ("memory_scope 生效", test_memory_scope_is_applied),
        ("取消 kill 工具子进程", test_cancel_kills_running_tool_process),
        ("中断后进程已停止", test_interrupt_kills_process_before_returning_control),
        ("force_stop 联动取消", test_force_stop_calls_process_canceller),
    ]
    return run("受限子进程自检", checks)


if __name__ == "__main__":
    raise SystemExit(main())
