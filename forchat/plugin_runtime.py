"""One dependency and lifecycle manager for built-in and third-party plugin services."""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import threading
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any

from .plugin_host import ENFORCED_PERMISSIONS, PluginHost
from .plugin_registry import PluginRegistry, plugin_roots, sha256_file
from .services import Services, ServiceUnavailable


def _list(variable, fallback=""):
    return {part.strip() for part in os.environ.get(variable, fallback).split(",") if part.strip()}


@dataclass
class _Spec:
    folder: Path
    manifest: dict
    grants: set
    hooks: dict | None = None
    defaults: tuple = ()

    def revision(self, deps):
        if self.hooks is not None:
            return ""
        entry = self.folder / self.manifest["entry"]
        if entry.resolve() != entry or not entry.is_file():
            raise ValueError("无效的插件入口")
        source = [self.manifest, sha256_file(entry), {key: ref.identity() for key, ref in deps.items()}]
        return hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()

    @property
    def id(self):
        return self.manifest["id"]


class _WaitingForService(ServiceUnavailable):
    pass


class PluginRuntime:
    def __init__(self, root: Path | None = None, grants: set[str] | None = None,
                 allowed: set[str] | None = None, *, trusted=None):
        self.root = root
        self.grants = set(grants) if grants is not None else _list("FORCHAT_PLUGIN_GRANTS", "process")
        self.allowed = set(allowed) if allowed is not None else _list(
            "FORCHAT_PLUGIN_ALLOWED_PERMISSIONS", "process,network,filesystem")
        self.trusted = set(trusted) if trusted is not None else _list("FORCHAT_TRUSTED_PLUGINS")
        self.services = Services()
        self.hosts: dict[str, PluginHost] = {}
        self.errors: dict[str, str] = {}
        self._specs: dict[str, _Spec] = {}
        self._waiting: dict[str, str] = {}
        self._paused: set[str] = set()
        self._saved_grants: dict[str, set[str]] = {}
        self._lock = threading.RLock()
        self._started = False
        self._builtins = False
        self.install_builtins()

    def install_builtins(self):
        from .builtin_providers import install
        with self._lock:
            if not self._builtins:
                self._builtins = True
                install(self)
        return self

    def mount(self, plugin_id, register, *, provides=(), requires=None, version="1", label=None,
              start=None, stop=None, defaults=(), permissions=()):
        """Mount trusted application code with the same declarations and hooks as a v2 package."""
        manifest = PluginRegistry.validate({
            "id":plugin_id, "name":label or plugin_id, "manifest_version":"2", "api_version":"2",
            "version":version, "runtime":"inprocess", "entry":"plugin.py",
            "capabilities":["provider", "tools"] if provides else ["tools"], "permissions":list(permissions),
            "provides":list(provides), "requires":dict(requires or {}),
        })
        with self._lock:
            hooks = {"register":register, "start":start, "stop":stop}
            spec = _Spec(Path(__file__).parent, manifest, set(permissions), hooks, tuple(defaults))
            self._add(spec)
            return self._activate(spec)

    def _read(self, folder):
        folder = folder.absolute()
        if folder.resolve() != folder or (folder / "plugin.json").resolve() != folder / "plugin.json":
            raise ValueError("插件目录或清单不能经过链接")
        manifest = PluginRegistry.validate(json.loads((folder / "plugin.json").read_text(encoding="utf-8")))
        if manifest.get("manifest_version") != "2":
            return None
        if manifest["id"] != folder.name:
            raise ValueError("插件目录与 ID 不一致")
        if manifest["runtime"] == "inprocess" and manifest["id"] not in self.trusted:
            raise PermissionError("进程内插件必须由宿主显式信任")
        return _Spec(folder, manifest, set(self._saved_grants.get(manifest["id"], self.grants)))

    def _add(self, spec):
        if spec.id in self._specs:
            raise ValueError(f"重复的插件 ID：{spec.id}")
        self._specs[spec.id] = spec

    def _lookup(self, plugin_id):
        if spec := self._specs.get(plugin_id):
            return spec
        from .plugin_registry import SAFE_ID
        if not isinstance(plugin_id, str) or not SAFE_ID.fullmatch(plugin_id):
            raise ValueError("无效的插件 ID")
        for base in plugin_roots(self.root):
            folder = base / plugin_id
            if folder.resolve() != folder or not (folder / "plugin.json").is_file():
                continue
            if spec := self._read(folder):
                self._add(spec)
            return spec
        return None

    def _authorize(self, spec):
        requested = set(spec.manifest.get("permissions", []))
        if unsupported := requested - ENFORCED_PERMISSIONS:
            raise PermissionError(f"unsupported permissions: {sorted(unsupported)}")
        if spec.hooks is None and (blocked := requested - self.allowed):
            raise PermissionError(f"plugin {spec.id} blocked by permission policy: {sorted(blocked)}")
        if missing := requested - spec.grants:
            raise PermissionError(f"plugin {spec.id} lacks grants: {sorted(missing)}")

    def _start(self, spec):
        self._authorize(spec)
        requirements = spec.manifest.get("requires", {})
        for name in requirements.values():
            if ":" not in name and not self.services.default_id(name):
                pending = {key for key in self._waiting if name in self._specs[key].manifest.get("provides", [])}
                pending.update(item["id"] for item in self.services.catalog(name))
                if len(pending) > 1:
                    raise _WaitingForService(f"服务 {name} 有多个实现，请指定插件 ID。")
        try:
            deps = self.services.dependencies(requirements)
        except ServiceUnavailable as exc:
            raise _WaitingForService(str(exc)) from exc
        if spec.manifest["runtime"] == "process":
            permissions = spec.manifest.get("permissions", [])
            for dep in deps.values():
                if dep.service == "terminal" and spec.id not in self.trusted:
                    raise PermissionError("借用终端的插件必须由宿主显式信任")
                if dep.service == "model" and dep.metadata.get("configurable") and "network" not in permissions:
                    raise PermissionError("使用模型端点需要 network 权限")
        revision = spec.revision(deps)
        host = PluginHost(spec.folder, spec.manifest, spec.grants, hooks=spec.hooks, defaults=spec.defaults)
        try:
            host.start(deps, self._exited)
            if host.ctx is None or host.status() != "running" or revision != spec.revision(deps):
                raise RuntimeError("插件启动时已退出或被修改")
            host.register_tools()
            self.services.publish(spec.id, spec.manifest["version"], host.ctx.providers,
                                  defaults=spec.defaults, revision=revision)
            self.hosts[spec.id] = host
        except BaseException:
            host.stop()
            raise
        self._waiting.pop(spec.id, None)
        self.errors.pop(spec.id, None)
        return host

    def _exited(self, host: PluginHost, channel):
        with self._lock:
            if self.hosts.get(host.plugin_id) is host and host.channel is channel:
                self._stop(host.plugin_id)
                self.errors[host.plugin_id] = "插件进程已退出"

    def _activate(self, spec):
        self._paused.discard(spec.id)
        self.errors.pop(spec.id, None)
        self._waiting.pop(spec.id, None)
        try:
            self._start(spec)
        except _WaitingForService as exc:
            self._waiting[spec.id] = str(exc)
        except Exception as exc:
            self.errors[spec.id] = f"{type(exc).__name__}: {exc}"[:240]
            raise
        self._settle()
        return self.hosts.get(spec.id)

    def _settle(self):
        """Resolve pending plugins in dependency order. Never retry a failed entry in a tight loop."""
        while True:
            count = len(self._waiting)
            for name in list(self._waiting):
                try:
                    self._start(self._specs[name])
                except _WaitingForService as exc:
                    self._waiting[name] = str(exc)
                except Exception as exc:
                    self.errors[name] = f"{type(exc).__name__}: {exc}"[:240]
                    self._waiting.pop(name, None)
            if len(self._waiting) == count:
                self._describe_cycles()
                break

    def _describe_cycles(self):
        graph = {}
        for name in self._waiting:
            edges = set()
            for target in self._specs[name].manifest.get("requires", {}).values():
                kind, _, dep = target.partition(":")
                provider = dep or self.services.default_id(kind)
                if not provider:
                    candidates = [key for key in self._waiting if kind in self._specs[key].manifest.get("provides", [])]
                    if len(candidates) == 1:
                        provider = candidates[0]
                if provider in self._waiting:
                    edges.add(provider)
            graph[name] = edges
        while graph:
            try:
                TopologicalSorter(graph).prepare()
                return
            except CycleError as exc:
                path = exc.args[1]
                for plugin in set(path):
                    self._waiting[plugin] = "服务循环依赖：" + " → ".join(path)
                    graph.pop(plugin, None)

    def ensure_started(self, store=None):
        with self._lock:
            self.install_builtins()
            if self._started:
                return
            if store is not None or self is _RUNTIME:
                from .plugin_permissions import restore_permissions
                self._saved_grants = restore_permissions(self, store)
            self._started = True
            folders = (f for base in plugin_roots(self.root) if base.is_dir() for f in sorted(base.iterdir()))
            for folder in folders:
                if folder.resolve() != folder or not (folder / "plugin.json").is_file():
                    continue
                try:
                    spec = self._read(folder)
                    if spec is None or not spec.manifest.get("enabled", True):
                        continue
                    if spec.id in self._specs and self._specs[spec.id].folder == folder:
                        continue
                    self._add(spec)
                    self._waiting[spec.id] = ""
                except Exception as exc:
                    self.errors[folder.name] = f"{type(exc).__name__}: {exc}"[:240]
            self._settle()

    def start_plugin(self, folder: Path, manifest: dict[str, Any]):
        with self._lock:
            spec = self._read(folder)
            if spec is None or spec.manifest != manifest:
                raise ValueError("插件清单不匹配")
            self._add(spec)
            return self._activate(spec)

    def start_by_id(self, plugin_id):
        with self._lock:
            host = self.hosts.get(plugin_id)
            if host and host.status() == "running":
                return host
            if host:
                self._stop(plugin_id)
            if spec := self._lookup(plugin_id):
                return self._activate(spec)
            return None

    def _stop(self, plugin_id):
        for name, other in reversed(list(self.hosts.items())):
            if any(ref.provider == plugin_id for ref in other.dependencies.values()):
                self._stop(name)
                self._waiting[name] = f"等待 {plugin_id}"
        host = self.hosts.pop(plugin_id, None)
        if host is None:
            return False
        self.services.withdraw(plugin_id)
        try:
            host.stop()
        except Exception as exc:
            self.errors[plugin_id] = f"清理失败：{exc}"[:240]
        return True

    def stop_plugin(self, plugin_id):
        with self._lock:
            waiting = self._waiting.pop(plugin_id, None) is not None
            if plugin_id in self._specs:
                self._paused.add(plugin_id)
            return self._stop(plugin_id) or waiting

    def unmount(self, plugin_id):
        """Release one registration, keeping its files and the user's authorization intact."""
        with self._lock:
            spec = self._specs.get(plugin_id)
            if spec is None:
                return False
            self._stop(plugin_id)
            if spec.hooks is None:
                self._saved_grants[plugin_id] = set(spec.grants)
            self._specs.pop(plugin_id)
            self._waiting.pop(plugin_id, None)
            self._paused.discard(plugin_id)
            self.errors.pop(plugin_id, None)
            return True

    def grant_plugin(self, plugin_id, permissions):
        with self._lock:
            if unsupported := permissions - ENFORCED_PERMISSIONS:
                raise PermissionError(f"unsupported permissions: {sorted(unsupported)}")
            if blocked := permissions - self.allowed:
                raise PermissionError(f"permissions blocked by policy: {sorted(blocked)}")
            spec = self._lookup(plugin_id)
            if not spec:
                return None
            changed = not permissions <= spec.grants
            spec.grants.update(permissions)
            if changed and plugin_id in self.hosts:
                return self.restart_plugin(plugin_id)
            if plugin_id not in self._paused and spec.manifest.get("enabled", True) and (
                    set(spec.manifest.get("permissions", ())) <= spec.grants):
                self.start_by_id(plugin_id)
            return self.hosts.get(plugin_id) or spec

    def revoke_plugin(self, plugin_id, permissions):
        with self._lock:
            spec = self._lookup(plugin_id)
            if not spec:
                return None
            spec.grants.difference_update(permissions)
            if permissions.intersection(spec.manifest.get("permissions", [])):
                self._stop(plugin_id)
                self._waiting.pop(plugin_id, None)
            return spec

    def restart_plugin(self, plugin_id):
        with self._lock:
            spec = self._lookup(plugin_id)
            if not spec:
                return None
            if spec.hooks is None:
                replacement = self._read(spec.folder)
                if not replacement or replacement.id != plugin_id:
                    raise ValueError("更新的插件 ID 不一致")
                replacement.grants = set(spec.grants)
                self._authorize(replacement)
                self._specs[plugin_id] = spec = replacement
            self._stop(plugin_id)
            return self._activate(spec)

    def close(self):
        with self._lock:
            for name in reversed(list(self._specs)):
                self.unmount(name)
            self.services.clear_defaults()
            self._saved_grants.clear()
            self.errors.clear()
            self._started = self._builtins = False

    def set_allowed(self, permissions):
        unsupported = permissions - ENFORCED_PERMISSIONS
        if unsupported:
            raise PermissionError(f"unsupported permissions: {sorted(unsupported)}")
        with self._lock:
            self.allowed = set(permissions)
            for name, host in list(self.hosts.items()):
                if host.hooks is None and set(host.manifest.get("permissions", [])) - self.allowed:
                    self._stop(name)
            return set(self.allowed)

    def snapshot(self):
        with self._lock:
            plugins = {}
            for key, spec in self._specs.items():
                host = self.hosts.get(key)
                plugins[key] = {
                    "id": key, "name":spec.manifest["name"], "version":spec.manifest["version"],
                    "embedded":spec.hooks is not None,
                    "dependencies":{k:r.provider for k,r in host.dependencies.items()} if host else {},
                    "status": host.status() if host else (
                        "waiting" if key in self._waiting else "error" if key in self.errors else "stopped"),
                    "started_at": host.started_at if host else None,
                    "tools": sorted(host.registrations) if host else [],
                    "capabilities": spec.manifest.get("capabilities", []),
                    "permissions": spec.manifest.get("permissions", []),
                    "granted":sorted(spec.grants.intersection(spec.manifest.get("permissions", []))),
                    "sandbox": "appcontainer" if host and host.sandbox else spec.manifest["runtime"],
                    "network": "allow" if "network" in spec.manifest.get("permissions", []) else "deny",
                    "provides": spec.manifest.get("provides", []), "requires":spec.manifest.get("requires", {}),
                }
            return {"plugins": plugins, "services": self.services.catalog(), "waiting":dict(self._waiting),
                    "errors":dict(self.errors), "policy":{"allowed_permissions":sorted(self.allowed)}}


_RUNTIME = PluginRuntime()


def snapshot():
    """Inspect without activating disk plugins."""
    return _RUNTIME.snapshot()


def services() -> Services:
    return _RUNTIME.install_builtins().services


def ensure_started(store=None) -> PluginRuntime:
    _RUNTIME.ensure_started(store)
    return _RUNTIME


def stop(plugin_id: str) -> bool:
    return _RUNTIME.stop_plugin(plugin_id)


def start(plugin_id: str) -> bool:
    _RUNTIME.ensure_started()
    return _RUNTIME.start_by_id(plugin_id) is not None


def restart(plugin_id: str) -> bool:
    _RUNTIME.ensure_started()
    return _RUNTIME.restart_plugin(plugin_id) is not None


def change_grants(store, plugin_id, permissions, *, grant):
    from .plugin_permissions import save_permissions
    runtime = ensure_started(store)
    update = runtime.grant_plugin if grant else runtime.revoke_plugin
    entry = update(plugin_id, permissions)
    if entry is None:
        return False
    save_permissions(store, plugin_id, entry.grants)
    return True


def set_policy(permissions: set[str]) -> set[str]:
    return _RUNTIME.set_allowed(permissions)


def close() -> None:
    _RUNTIME.close()


atexit.register(close)
