"""Observable implementation provenance; unknown external versions stay explicit."""
from __future__ import annotations

import hashlib
import inspect
import subprocess
import sys
from pathlib import Path
from typing import Any

from .evaluation_cases import digest


def _source(function: Any) -> dict[str, Any]:
    result = {"module": getattr(function, "__module__", None),
              "qualname": getattr(function, "__qualname__", type(function).__qualname__)}
    try:
        source = inspect.getsourcefile(inspect.unwrap(function))
        path = Path(source).resolve() if source else None
        if path is None or not path.is_file():
            raise ValueError("Python source is unavailable")
        result.update(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    except (OSError, TypeError, ValueError) as exc:
        result["unknown"] = str(exc)
    if getattr(function, "__closure__", None):
        result["unversioned_state"] = "closure values are not captured"
    return result


def implementation_fingerprint(external_tools: dict, declared_tools: list[str]) -> dict[str, Any]:
    from . import exec as process_exec
    from . import registry

    package = Path(__file__).resolve().parent
    files = [{"path": path.relative_to(package).as_posix(),
              "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
             for path in sorted(package.rglob("*.py")) if "__pycache__" not in path.parts]
    git: dict[str, Any] = {"commit": None, "dirty": None}
    try:
        head = process_exec.run_simple(["git", "rev-parse", "HEAD"], cwd=package.parent,
                                       scrub=True, timeout=5)
        status = process_exec.run_simple(["git", "status", "--porcelain", "--untracked-files=normal"],
                                         cwd=package.parent, scrub=True, timeout=5)
        if head.returncode == 0 and status.returncode == 0:
            git.update(commit=head.stdout.strip(), dirty=bool(status.stdout.strip()))
        else:
            git["unknown"] = "git metadata is unavailable"
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        git["unknown"] = f"{type(exc).__name__}: {exc}"
    tools = {}
    for name in declared_tools:
        if name not in external_tools:
            tools[name] = {"implementation": "Runtime builtin", "source": "forchat source tree"}
            continue
        item = {"caller": _source(external_tools[name][1])}
        registered = registry.REGISTRY.get(name)
        if registered is not None:
            function = registered.func or registered.raw_caller
            if function is not None:
                item["registered_implementation"] = _source(function)
            if registered.raw_caller is not None:
                item["external_version"] = "unknown: caller source does not lock the remote implementation"
        else:
            item["registered_implementation"] = {"unknown": "injected callable has no registry entry"}
        module = sys.modules.get("forchat.plugin_runtime")
        host = getattr(getattr(module, "_RUNTIME", None), "hosts", {}).get(name.split(".", 1)[0])
        if host is not None:
            root = Path(host.plugin_dir)
            plugin_files = [{"path": path.relative_to(root).as_posix(),
                             "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                            for path in sorted(root.rglob("*")) if path.is_file()
                            and "__pycache__" not in path.parts and path.suffix in {".py", ".json"}]
            item["plugin_sources"] = {"sha256": digest(plugin_files), "files": plugin_files}
        tools[name] = item
    return {"forchat_source": {"sha256": digest(files), "files": files}, "git": git,
            "python": sys.version, "tools": tools,
            "scope": "source bytes observed before evaluation; external services, binaries and dynamic state may be unknown"}
