"""Windows ACL 沙箱自检（非 Windows 直接跳过）。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat import subproc, tools  # noqa: F401

WINDOWS = sys.platform == "win32"

try:
    import pytest

    pytestmark = pytest.mark.skipif(not WINDOWS, reason="ACL 沙箱只在 Windows 验证")
except ImportError:                        # pragma: no cover
    pass

CHILD = """import pathlib
import sys

work = pathlib.Path(sys.argv[1])
outside = pathlib.Path(sys.argv[2])
try:
    (work / "in.txt").write_text("x", encoding="utf-8")
    print("IN-OK")
except OSError as exc:
    print("IN-FAIL", exc)
try:
    (outside / "out.txt").write_text("x", encoding="utf-8")
    print("OUT-OK")
except OSError as exc:
    print("OUT-FAIL", exc)
"""


def _run_child(work: Path, outside: Path, *, mode: str = "workspace-write",
               sandbox: bool = True, cwd: Path | None = None,
               workspace_override: Path | None = None):
    script = (work if work.is_dir() else tmpdir()) / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    env = dict(os.environ)
    if sandbox:
        env["FORCHAT_SANDBOX"] = "acl"
        env["FORCHAT_SANDBOX_WORKSPACE"] = str(workspace_override or work)
        env["FORCHAT_SANDBOX_MODE"] = mode
    else:
        env.pop("FORCHAT_SANDBOX", None)
    return subproc.run(
        [sys.executable, str(script), str(work), str(outside)],
        cwd=cwd or work, timeout=60, env=env,
    )


def test_workspace_write_allowed_outside_denied() -> None:
    work, outside = tmpdir(), tmpdir()
    proc = _run_child(work, outside)
    assert "IN-OK" in proc.stdout, proc.stdout + proc.stderr
    assert (work / "in.txt").is_file()
    assert not (outside / "out.txt").exists(), "工作区外写入必须被拒绝"
    assert "OUT-FAIL" in proc.stdout


def test_read_only_denies_workspace_write() -> None:
    work, outside = tmpdir(), tmpdir()
    proc = _run_child(work, outside, mode="read-only")
    assert not (work / "in.txt").exists(), "read-only 下工作区也不能写"
    assert "IN-FAIL" in proc.stdout, proc.stdout + proc.stderr


def test_appcontainer_and_acl_preserve_read_and_write_boundaries() -> None:
    """AppContainer runtime setup must leave the ACL launcher usable."""
    from forchat.primitives import IsolationPolicy

    app = subproc.run(
        [sys.executable, "-c", "import sys; print(sys.version_info.major)"],
        cwd=tmpdir(), timeout=60, isolation=IsolationPolicy(network="none"),
    )
    assert app.returncode == 0 and "3" in app.stdout, app
    for mode in ("workspace-write", "read-only"):
        work, outside = tmpdir(), tmpdir()
        result = _run_child(work, outside, mode=mode)
        assert result.returncode == 0, result
        assert ("IN-OK" if mode == "workspace-write" else "IN-FAIL") in result.stdout, result
        assert "OUT-FAIL" in result.stdout, result
        assert not (outside / "out.txt").exists()


def test_acl_migrates_legacy_runtime_grant_when_started_first() -> None:
    """An old package ACE must not require an AppContainer launch to repair it."""
    from forchat import exec as exec_mod
    from forchat.env_scrub import clean_environ

    work = tmpdir()
    runtime = work.parent / f"{work.name}-runtime"
    runtime.mkdir()
    source = runtime / "runtime.txt"
    source.write_text("ACL-RUNTIME-READ-OK", encoding="utf-8")
    code = (
        "import ctypes,os,sys\nfrom pathlib import Path\n"
        "from forchat import sandbox_appcontainer as app, sandbox_win as acl\n"
        "sid=ctypes.c_void_p()\n"
        "assert app._userenv.DeriveAppContainerSidFromAppContainerName("
        "'ForChatRuntime',ctypes.byref(sid)) == 0\n"
        f"app._grant(Path({str(runtime)!r}), app._sid_text(sid), 'read-only')\n"
        "app._advapi.FreeSid(sid)\n"
        f"sys.base_prefix={str(runtime)!r}\n"
        f"raise SystemExit(acl.spawn_confined([os.environ['COMSPEC'], '/c', 'type', {str(source)!r}], "
        f"Path({str(work)!r}), 'workspace-write'))\n"
    )
    result = exec_mod.run_simple([sys.executable, "-c", code],
                                 cwd=Path(__file__).resolve().parents[1], env=clean_environ(), timeout=60)
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert "ACL-RUNTIME-READ-OK" in result.stdout, result


def test_fail_closed_when_grant_fails() -> None:
    bad = tmpdir() / "not-a-dir"
    bad.write_text("x", encoding="utf-8")
    work = tmpdir()
    try:
        _run_child(work, tmpdir(), cwd=work, workspace_override=bad)
    except subproc.SandboxUnavailable as exc:
        assert "forchat-acl-run" in str(exc)
    else:
        raise AssertionError("沙箱启动失败时必须 fail-closed，不能退化成普通进程")


def test_sandbox_off_runs_normally() -> None:
    work, outside = tmpdir(), tmpdir()
    _run_child(work, outside, sandbox=False)
    assert (work / "in.txt").is_file()
    assert (outside / "out.txt").is_file(), "关闭沙箱时不限制写入"


def test_launcher_fail_closed_on_grant_error() -> None:
    """ACL/令牌安装失败时 launcher 必须 127，不能落到无约束执行。"""
    from forchat import sandbox_win

    original = sandbox_win.spawn_confined

    def boom(*_args, **_kwargs):
        raise sandbox_win.SandboxError("SetNamedSecurityInfoW Win32 5")

    sandbox_win.spawn_confined = boom
    try:
        code = sandbox_win.main([
            "--workspace", str(tmpdir()), "--mode", "workspace-write",
            "--", "cmd", "/c", "echo", "hi",
        ])
    finally:
        sandbox_win.spawn_confined = original
    assert code == 127


def main() -> int:
    if not WINDOWS:
        print("跳过：ACL 沙箱仅支持 Windows")
        return 0
    checks = [
        ("工作区可写/外部拒绝", test_workspace_write_allowed_outside_denied),
        ("read-only 全拒", test_read_only_denies_workspace_write),
        ("AppContainer 后 ACL 读写边界保持", test_appcontainer_and_acl_preserve_read_and_write_boundaries),
        ("ACL 首次启动迁移旧 runtime 授权", test_acl_migrates_legacy_runtime_grant_when_started_first),
        ("授权失败 fail-closed", test_fail_closed_when_grant_fails),
        ("launcher 安装失败 127", test_launcher_fail_closed_on_grant_error),
        ("关闭沙箱不受限", test_sandbox_off_runs_normally),
    ]
    return run("Windows ACL 沙箱自检", checks)


if __name__ == "__main__":
    raise SystemExit(main())
