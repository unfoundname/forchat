"""从 plugins/<name>/plugin.py 加载旧版 v1 工具，v2 服务由 PluginRuntime 统一加载。

边界：
- 插件是**可信代码**，启用即等同让它在当前进程执行；
- 插件必须用 `forchat.registry.tool` 注册工具，用 `forchat.exec` 起子进程；
- 内置工具名不允许被插件覆盖；插件之间也不允许重名；
- 默认只扫项目根 `plugins/`，可用 `FORCHAT_PLUGINS` 指向别处。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock

from . import registry


@dataclass
class PluginInfo:
    name: str
    path: Path
    registrations: dict[str, registry.Tool] = field(default_factory=dict, repr=False)
    error: str = ""

    @property
    def tools(self):
        return [name for name, impl in self.registrations.items() if registry.REGISTRY.get(name) is impl]


_LOADED: dict[str, tuple[dict, list[PluginInfo]]] = {}
_lock = RLock()


def plugins_dir(root: Path | str | None = None) -> Path:
    if root is not None:
        return Path(root)
    env = os.environ.get("FORCHAT_PLUGINS")
    return Path(env) if env else Path.cwd() / "plugins"


def _manifest(folder: Path) -> dict:
    path = folder / "plugin.json"
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path} 不是合法 JSON：{exc}") from exc
    return raw if isinstance(raw, dict) else {}


def load_plugins(root: Path | str | None = None,
                 force: bool = False) -> list[PluginInfo]:
    base = plugins_dir(root)
    key = str(base.resolve())
    with _lock:
        if not force and key in _LOADED:
            previous, entries = _LOADED[key]
            # A scoped catalog can go away after discovery. Never advertise
            # an unregistered tool or bind a name now owned by another plugin.
            if previous is registry.REGISTRY or all(len(p.tools) == len(p.registrations) for p in entries):
                return entries
        found = _discover(base)
        _LOADED[key] = (registry.REGISTRY, found)
        return found


def _discover(base: Path) -> list[PluginInfo]:
    found: list[PluginInfo] = []
    if not base.is_dir():
        return found

    for folder in sorted(base.iterdir()):
        entry = folder / "plugin.py"
        if not (folder.is_dir() and entry.is_file()):
            continue
        info = PluginInfo(name=folder.name, path=entry)
        try:
            manifest = _manifest(folder)
        except ValueError as exc:
            info.error = str(exc)
            found.append(info)
            continue
        if manifest.get("enabled", True) is False:
            continue
        if manifest.get("manifest_version") == "2":
            continue

        before = dict(registry.REGISTRY)
        module_name = f"forchat_plugin_{folder.name}_{abs(hash(str(entry)))}"
        try:
            spec = importlib.util.spec_from_file_location(module_name, entry)
            if spec is None or spec.loader is None:
                raise RuntimeError(f"无法加载 {entry}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
        except Exception as exc:  # noqa: BLE001 - 插件错误不拖垮主进程
            info.error = f"{type(exc).__name__}: {exc}"
            # 回滚该插件新增/覆盖的工具，避免半加载状态
            for name in list(registry.REGISTRY):
                if name not in before:
                    registry.REGISTRY.pop(name, None)
            registry.REGISTRY.update(before)
            found.append(info)
            continue

        new_names = [name for name in registry.REGISTRY
                     if registry.REGISTRY[name] is not before.get(name)]
        conflicts = [name for name in new_names if name in before]
        for name in new_names:
            if name in before:
                registry.REGISTRY[name] = before[name]
        if conflicts:
            info.error = f"工具名与已有工具冲突，已拒绝：{conflicts}"
            for name in new_names:
                if name not in before:
                    registry.REGISTRY.pop(name, None)
        else:
            info.registrations = {tool: registry.REGISTRY[tool] for tool in sorted(new_names)}
        found.append(info)

    return found


def tool_names() -> set[str]:
    names: set[str] = set()
    for info in load_plugins():
        names.update(info.tools)
    return names
