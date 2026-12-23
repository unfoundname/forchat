"""Provision the Windows resource editor for managed Electron builds."""
import hashlib
import json
import shutil
from pathlib import Path
from uuid import uuid4

from . import subproc
from .isolation import current
from .node_check_environment import download

_WINCODE = "winCodeSign-2.6.0"
_SHA256 = "cdaec7154dda7cc31f88d886e2489379a0625a737d610b5ae7f62a12f16743a4"
_URL = f"https://github.com/electron-userland/electron-builder-binaries/releases/download/{_WINCODE}/{_WINCODE}.7z"


def prepare_resource_editor(work: Path, cache: Path, argv):
    if len(argv) < 3 or argv[1] != "run":
        return
    manifest = work / "package.json"
    builder = work / "node_modules/app-builder-lib/package.json"
    if not builder.is_file() or not manifest.is_file():
        return
    script = json.loads(manifest.read_text("utf8")).get("scripts", {}).get(argv[2], "")
    if "electron-builder" not in script or json.loads(builder.read_text("utf8")).get("version") != "24.13.3":
        return
    parent = cache / "winCodeSign"
    dest = parent / _WINCODE
    if dest.resolve() != dest:
        raise ValueError("资源工具缓存经过链接")
    if dest.is_dir():
        editors = [dest / f"rcedit-{arch}.exe" for arch in ("ia32", "x64")]
        if all(editor.is_file() and editor.resolve() == editor for editor in editors):
            return
        raise ValueError("Windows 资源工具缓存不完整，缺少可用的 rcedit")
    parent.mkdir(parents=True, exist_ok=True)
    scratch = parent / ("stage-" + uuid4().hex)
    scratch.mkdir()
    try:
        data = None
        for item in parent.glob("*.7z"):
            if item.resolve() == item and item.is_file() and item.stat().st_size == 5635384:
                blob = item.read_bytes()
                if hashlib.sha256(blob).hexdigest() == _SHA256:
                    data = blob
                    break
        if data is None:
            if (policy := current()) is None or policy.network != "egress":
                raise ValueError("离线缓存缺少已经校验的 Windows 资源工具")
            data = download(_URL)
            if hashlib.sha256(data).hexdigest() != _SHA256:
                raise ValueError("资源工具校验失败")
        archive = scratch / "vendor.7z"
        archive.write_bytes(data)
        unpacked = scratch / "windows-tools"
        seven = work / "node_modules/7zip-bin/win/x64/7za.exe"
        if seven.resolve() != seven or not seven.is_file():
            raise ValueError("候选工作树缺少 7-Zip 解包工具")
        result = subproc.run([str(seven), "x", "-bd", str(archive), "-o" + str(unpacked),
                              "-xr!darwin", "-xr!linux"], cwd=work, timeout=90)
        if result.returncode or not (unpacked / "rcedit-x64.exe").is_file():
            raise RuntimeError((result.stderr or result.stdout)[-1000:])
        try:
            unpacked.rename(dest)
        except FileExistsError:
            if not dest.is_dir():
                raise
    finally:
        shutil.rmtree(scratch)
