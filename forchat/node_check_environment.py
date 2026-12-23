"""Prepare a locked Windows Node integration candidate without running project install hooks."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import tarfile
import time
from urllib.request import Request, urlopen

from . import subproc
from .command_result import EnvironmentPrerequisite
from .isolation import current
from .workspace_pnpm import validate_dependency


_NODE_VERSION = "22.15.0"
_PNPM_VERSION = "9.15.9"
_NPM_VERSION = "10.9.2"
_NATIVE_NODE_ABI = "127"
MANAGED_NODE_TOOLCHAIN = f"node-{_NODE_VERSION}:pnpm-{_PNPM_VERSION}:npm-{_NPM_VERSION}:abi-{_NATIVE_NODE_ABI}"


def download(url):
    with urlopen(Request(url, headers={"User-Agent": "ForChat-integration"}), timeout=90) as response:
        return response.read()


def registry_archive(name, version):
    metadata = json.loads(download(f"https://registry.npmjs.org/{name}/{version}"))["dist"]
    url = metadata["tarball"]
    if not url.startswith("https://registry.npmjs.org/"):
        raise ValueError("Unexpected registry tarball origin")
    data = download(url)
    algorithm, encoded = metadata["integrity"].split("-", 1)
    if algorithm != "sha512" or hashlib.sha512(data).digest() != base64.b64decode(encoded):
        raise ValueError(f"Registry integrity mismatch: {name}")
    return tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")


def unpack_file(archive, name, target):
    member = archive.getmember(name)
    if not member.isfile():
        raise ValueError(f"Missing package file: {name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with archive.extractfile(member) as src, target.open("wb") as dst:
        shutil.copyfileobj(src, dst)


def _respect_copy_import(manager: Path) -> dict[Path, bytes]:
    """pnpm 9.15.9 overrides explicit copy for packages with build scripts.

    Its optional Windows reflink addon aborts (rather than throwing) on an
    AppContainer DOS-device mount. A plain copy gives the required private,
    writable package files even for these dependencies.
    """
    original = b'switch (packageImportMethod ?? "auto")'
    fixed = b'switch (process.env.FORCHAT_PNPM_COPY_ONLY === "1" ? "copy" : packageImportMethod ?? "auto")'
    # pnpm executes imports both on the main thread and in a separately
    # bundled worker; changing only the CLI leaves worker imports unaffected.
    bundles = {path: path.read_bytes() for path in
               (manager / "dist/pnpm.cjs", manager / "dist/worker.js")}
    if (json.loads((manager / "package.json").read_text("utf8")).get("version") != _PNPM_VERSION
            or any(data.count(original) != 1 for data in bundles.values())):
        raise ValueError("Unsupported managed pnpm importer; cannot guarantee copy-only installation")
    for path, data in bundles.items():
        path.write_bytes(data.replace(original, fixed))
    return bundles


def _install_script_npm(manifest, nm, runner, *, offline, toolchain):
    scripts = manifest.get("scripts") or {}
    if not any(isinstance(script, str) and re.search(r"(?:^|&&|\|\||;)\s*(?:call\s+)?npm(?:\.cmd)?\s", script, re.I)
               for script in scripts.values()):
        return
    bin_dir = nm / ".bin"
    shim = bin_dir / "npm.cmd"
    if shim.exists():
        return
    # The Windows Node runtime npm tarball supplies node.exe alone. A script
    # invoking npm must see a real CLI, including during offline cache reuse.
    if offline:
        if toolchain is None or not (toolchain / f"npm-{_NPM_VERSION}.tgz").is_file():
            raise ValueError("离线工具链缺少 npm 10.9.2；请先联网准备完整环境")
        archive = tarfile.open(toolchain / f"npm-{_NPM_VERSION}.tgz", "r:gz")
    else:
        archive = registry_archive("npm", _NPM_VERSION)
    with archive:
        archive.extractall(runner / "npm", filter="data")
    bin_dir.mkdir(exist_ok=True)
    shim.write_text('@echo off\n"%~dp0..\\.forchat-runtime\\node.exe" '
                    '"%~dp0..\\.forchat-runtime\\npm\\package\\bin\\npm-cli.js" %*\n',
                    encoding="ascii")


def prepare_windows_pnpm(root, scratch, *, create_lock=False, offline=False, toolchain=None, deadline=None,
                         workspace=None):
    if os.name != "nt" or os.environ.get("PROCESSOR_ARCHITECTURE", "").upper() != "AMD64":
        raise ValueError("This integration runner requires Windows x64")
    manifest = json.loads((root / "package.json").read_text("utf8"))
    lockfile = root / "pnpm-lock.yaml"
    lock = (workspace.lock.decode("utf8") if workspace is not None else
            lockfile.read_text("utf8") if lockfile.is_file() or not create_lock else "")
    if lock and not lock.startswith("lockfileVersion: '9.0'"):
        raise EnvironmentPrerequisite("pnpm", "managed_dependencies_invalid", "Expected a pnpm v9 lockfile")
    importers = re.search(r"(?ms)^importers:\s*\n(.*?)(?=^\S|\Z)", lock)
    if workspace is None and importers and any(line.startswith("  ") and not line.startswith("   ") and line.strip() != ".:"
                         for line in importers[1].splitlines() if line.strip()):
        raise EnvironmentPrerequisite("pnpm", "managed_dependencies_invalid",
                                      "此锁包含多个 importer；受管单包安装不能签收整个 workspace")
    links = "link:|" if workspace is None else ""
    if re.search(rf"(?im)^\s*(?:tarball|directory|repo):|(?:specifier|version):\s*(?:file:|{links}git\+|https?://)", lock):
        raise ValueError("External lockfile sources are unsupported in the isolated installer")
    # Only registry dependencies enter the private install directory. No project .npmrc,
    # pnpmfile, scripts, hooks or workspace configuration are copied here.
    deps = {k: manifest[k] for k in ("dependencies", "devDependencies", "optionalDependencies") if k in manifest}
    for section in deps.values() if workspace is None else ():
        if not isinstance(section, dict):
            raise ValueError("依赖声明需要包名和版本映射")
        for name, spec in section.items():
            validate_dependency(name, spec)
    scratch.mkdir(parents=True, exist_ok=False)
    install_root = scratch if workspace is None else scratch / "candidate"
    if workspace is None:
        (install_root / "package.json").write_text(json.dumps(deps), "utf8")
    else:
        install_root.mkdir()
        workspace.stage(install_root)
    if lock:
        (install_root / "pnpm-lock.yaml").write_bytes(workspace.lock if workspace is not None else lock.encode("utf8"))
    node = scratch / "node.exe"
    if toolchain is not None:
        shutil.copy2(toolchain / "node.exe", node)
        shutil.copytree(toolchain / "manager", scratch / "manager")
        if offline and (toolchain / "store").is_dir():
            shutil.copytree(toolchain / "store", scratch / "store")
    elif offline:
        raise EnvironmentPrerequisite("node", "managed_toolchain_unavailable", "离线环境缺少已预配的 Node/pnpm 工具链")
    else:
        with registry_archive("node-win-x64", _NODE_VERSION) as archive:
            unpack_file(archive, "package/bin/node.exe", node)
        with registry_archive("pnpm", _PNPM_VERSION) as archive:
            archive.extractall(scratch / "manager", filter="data")
    manager = scratch / "manager/package"
    original_bundles = _respect_copy_import(manager)
    command = [str(node), "--v8-pool-size=2", str(manager / "bin/pnpm.cjs")]

    def timeout():
        return 900 if deadline is None else max(0.01, deadline-time.monotonic())

    selected = None
    if workspace is not None:
        listing = subproc.run(command + ["--recursive", "list", "--depth=-1", "--json", "--config.ignore-pnpmfile=true"],
                              cwd=install_root, timeout=timeout(), memory_mb=4096)
        if listing.returncode:
            raise RuntimeError((listing.stdout + listing.stderr)[-1600:])
        selected = workspace.selected_packages(install_root, listing.stdout)
    use_store = current() or offline or toolchain is not None or not lock
    store = "store" if workspace is None else "../store"
    result = subproc.run(command + ["install",
                          *(["--offline"] if offline else []),
                          "--frozen-lockfile" if lock else "--no-frozen-lockfile", "--ignore-scripts", "--ignore-pnpmfile",
                          *(["--ignore-workspace"] if workspace is None else []),
                          "--config.node-linker=hoisted", "--config.package-import-method=copy",
                          *(["--store-dir", store] if use_store else []),
                          "--network-concurrency=6", "--registry=https://registry.npmjs.org"],
                         cwd=install_root, timeout=timeout(), memory_mb=4096,
                         env_defaults={"UV_THREADPOOL_SIZE": "2", "PNPM_WORKERS": str(os.cpu_count() or 1),
                                       "FORCHAT_PNPM_COPY_ONLY": "1"})
    (scratch / "install.log").write_text(result.stdout + result.stderr, "utf8")
    if result.returncode:
        raise RuntimeError((result.stdout + result.stderr)[-1600:])
    for path, data in original_bundles.items():
        path.write_bytes(data)
    nm = install_root / "node_modules"
    required = set(deps.get("dependencies", {})) | set(deps.get("devDependencies", {}))
    for name in required if workspace is None else ():
        if not (nm / name / "package.json").is_file():
            raise RuntimeError(f"pnpm 未生成声明的依赖 {name}")
    if "better-sqlite3" in {key for group in deps.values() for key in group}:
        package = nm / "better-sqlite3"
        version = json.loads((package / "package.json").read_text("utf8"))["version"]
        if not re.fullmatch(r"\d+\.\d+\.\d+", version):
            raise ValueError("Invalid better-sqlite3 version")
        filename = f"better-sqlite3-v{version}-node-v{_NATIVE_NODE_ABI}-win32-x64.tar.gz"
        binary = ((toolchain / filename).read_bytes() if offline else
                  download(f"https://github.com/WiseLibs/better-sqlite3/releases/download/v{version}/{filename}"))
        with tarfile.open(fileobj=io.BytesIO(binary), mode="r:gz") as archive:
            unpack_file(archive, "build/Release/better_sqlite3.node", package / "build/Release/better_sqlite3.node")
    runner = nm / ".forchat-runtime"
    runner.mkdir(parents=True)
    shutil.copy2(node, runner / "node.exe")
    _install_script_npm(manifest, nm, runner, offline=offline, toolchain=toolchain)
    if create_lock or current() is not None:
        (scratch / "manager/package").rename(runner / "pnpm")
    if workspace is not None:
        resolved_lock = (install_root / "pnpm-lock.yaml").read_bytes()
        if workspace.lock and resolved_lock != workspace.lock:
            raise ValueError("受管安装改写了冻结 workspace 锁文件")
        if not workspace.lock:
            workspace.validate_lock(selected, resolved_lock)
        workspace.publish(install_root, selected, resolved_lock)
        return
    if (root / "node_modules").exists():
        raise ValueError("Verification requires a clean candidate directory")
    if not lock:
        with lockfile.open("xb") as target:
            target.write((scratch / "pnpm-lock.yaml").read_bytes())
    nm.rename(root / "node_modules")
