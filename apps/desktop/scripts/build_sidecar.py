"""Build the ForChat Python sidecar with PyInstaller.

This is intentionally a packaging scaffold: it fails clearly when PyInstaller or
the project's runtime dependencies are not installed.
"""
from __future__ import annotations

import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DESKTOP = SCRIPT_DIR.parent
ROOT = DESKTOP.parents[1]
OUTPUT = DESKTOP / "sidecar-dist"
sys.path.insert(0, str(ROOT))

from forchat.ui_assets import WORKBENCH, ui_root  # noqa: E402


def verify_sidecar(target: Path) -> None:
    """Check actual tool discovery and the model transport in the bundled runtime."""
    from forchat.registry import load_tools, names

    load_tools()
    expected = set(names())
    binary = target / ("forchat-sidecar.exe" if os.name == "nt" else "forchat-sidecar")
    env = dict(os.environ, PYTHONPATH="", PYTHONNOUSERSITE="1")

    def probe(option, payload=""):
        return subprocess.run(
            [str(binary), option], cwd=target, env=env, check=True, input=payload,
            stdout=subprocess.PIPE, encoding="utf-8", errors="replace", timeout=60,
        ).stdout

    actual = set(json.loads(probe("--check-tools")))
    if not expected or expected != actual:
        raise SystemExit(f"打包工具清单不匹配，缺少 {sorted(expected-actual)}，多出 {sorted(actual-expected)}")
    print(f"sidecar tools: {len(actual)} verified")
    with tempfile.TemporaryDirectory() as folder:
        sample = "项目终端 · 你好 🌏"
        chunk = {"choices": [{"delta": {"content": sample}, "finish_reason": "stop"}]}
        script = Path(folder) / "offline.json"
        script.write_text(json.dumps([chunk]), encoding="utf-8")
        env["FORCHAT_STREAM_CHILD_SCRIPT"] = str(script)
        request = json.dumps({"model": "offline", "messages": [{"role": "user", "content": sample}]},
                             ensure_ascii=False)
        lines = probe("--stream-child", request + "\n").splitlines()
        if [json.loads(line) for line in lines] != [{"chunk": chunk}, {"done": True}]:
            raise SystemExit("打包后端的 UTF-8 模型传输检查失败")
    print("sidecar UTF-8 stream verified")


def workbench_build(*, build: bool = False) -> Path:
    if build and not os.environ.get("FORCHAT_UI_ROOT"):
        npm = shutil.which("npm")
        if not npm or not (WORKBENCH / "package.json").is_file():
            raise SystemExit("请安装 npm 并准备同级 front/workbench 项目，或设置 FORCHAT_UI_ROOT 指向已构建目录。")
        subprocess.run([npm, "run", "build:forchat"], cwd=WORKBENCH, check=True)
    directory = ui_root()
    if not (directory / "index.html").is_file():
        raise SystemExit(f"找不到办公桌入口 {directory / 'index.html'}，请先构建前端。")
    if directory.is_relative_to(OUTPUT.resolve()) or OUTPUT.resolve().is_relative_to(directory):
        raise SystemExit("办公桌输入目录与打包输出目录不能重叠。")
    return directory


def main() -> int:
    frontend = workbench_build(build=sys.argv[1:] == ["--build-ui"])
    if sys.argv[1:] == ["--build-ui"]:
        print(f"workbench: {frontend}")
        return 0
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("缺少 PyInstaller：python -m pip install pyinstaller", file=sys.stderr)
        return 1
    shutil.rmtree(OUTPUT, ignore_errors=True)
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onedir",
        "--name", "forchat-sidecar",
        "--distpath", str(OUTPUT),
        "--workpath", str(DESKTOP / ".pyinstaller"),
        "--specpath", str(DESKTOP / ".pyinstaller"),
        "--paths", str(ROOT),
        # Tool modules are discovered by pkgutil, outside the static import graph.
        "--collect-submodules", "forchat.tools",
        # The compiled DNS-SD extensions load several helpers dynamically.
        "--collect-submodules", "zeroconf",
        # The SDK imports WebSocket support only when a persistent session opens.
        "--collect-submodules", "websockets",
    ]
    # MCP entry scripts run from the shipped extensions directory. Include
    # their import graphs so their ForChat dependencies are in the executable.
    for entry in sorted((ROOT / "extensions").glob("*/mcp_server.py")):
        module = ".".join(entry.relative_to(ROOT).with_suffix("").parts)
        cmd.extend(["--hidden-import", module])
    # Some Python distributions load a CA policy file alongside ssl.py.
    ca_policy = Path(ssl.__file__).with_name("codex-rejected-cas.pem")
    if ca_policy.is_file():
        cmd.extend(["--add-data", f"{ca_policy}:."])
    for helper in ("project_node_stdio.mjs", "pnpm_gateway.cjs", "test_media.cjs"):
        cmd.extend(["--add-data", f"{ROOT / 'forchat' / helper}:forchat"])
    cmd.extend(["--add-data", f"{ROOT / 'forchat' / 'check_assets'}:forchat/check_assets"])
    cmd.append(str(DESKTOP / "sidecar_entry.py"))
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode:
        return proc.returncode
    # The sidecar's cwd is its own directory; examples and renderer assets
    # must travel with it.
    target = OUTPUT / "forchat-sidecar"
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".git", ".runs", ".worktrees", "node_modules")
    for name in ("examples", "extensions", "workers", "skills", "plugins"):
        if (ROOT / name).is_dir():
            shutil.copytree(ROOT / name, target / name, ignore=ignore)
    for name in ("mcp_servers.json", "pricing.json"):
        if (ROOT / name).is_file():
            shutil.copy2(ROOT / name, target / name)
    (target / "ui").mkdir()
    shutil.copy2(frontend / "index.html", target / "ui/index.html")
    if (frontend / "assets").is_dir():
        shutil.copytree(frontend / "assets", target / "ui/assets")
    verify_sidecar(target)
    print(f"sidecar: {target / 'forchat-sidecar.exe'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
