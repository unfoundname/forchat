"""The same registration and disposal API for host and manifest v2 plugins."""
from __future__ import annotations

import json
import sys
from collections.abc import Callable
from contextlib import ExitStack
from typing import Any

from .plugin_registry import SAFE_ID


class PluginContext:
    """Registration surface available to a plugin entry module."""

    def __init__(self, plugin_id: str, dependencies=None, *, emit=None) -> None:
        self.plugin_id = plugin_id
        self._dependencies = dict(dependencies or {})
        self._emit = emit
        self._stack = ExitStack()
        self._closed = False
        self._sealed = False
        self.providers: dict[str, tuple[Callable, dict]] = {}
        self.tools: dict[str, dict[str, Any]] = {}

    def require(self, alias):
        """Use only dependencies declared by this plugin at mount time."""
        if self._closed or alias not in self._dependencies:
            raise ValueError(f"{self.plugin_id} 未注入服务 {alias}")
        return self._dependencies[alias]

    def provide(self, name, handler=None, **metadata):
        """Publish a provider factory or request handler. Also usable as a decorator."""
        def register(callback):
            if (self._sealed or self._closed or not callable(callback)
                    or not isinstance(name, str) or not SAFE_ID.fullmatch(name)):
                raise ValueError(f"无效的服务注册 {name}")
            if name in self.providers:
                raise ValueError(f"重复注册服务 {name}")
            self.providers[name] = (callback, metadata)
            return callback
        return register if handler is None else register(handler)

    def on_dispose(self, callback):
        if self._closed or not callable(callback):
            raise ValueError("无效的清理回调")
        self._stack.callback(callback)
        return callback

    def seal(self, manifest):
        self._sealed = True
        if set(manifest.get("provides", ())) != self.providers.keys():
            raise ValueError("注册的服务与清单 provides 不匹配")
        if self.tools and not {"tool", "tools"}.intersection(manifest.get("capabilities", [])):
            raise ValueError("工具需要声明 tools 能力")
        for name, (_, meta) in self.providers.items():
            fields = {"label"}
            if name == "model":
                fields.update({"models", "context_window", "configurable"})
                names = meta.get("models")
                if (not isinstance(names, list) or len(names) > 64 or not names and not meta.get("configurable")
                        or any(not isinstance(n, str) or not n.strip() or n != n.strip()
                               or len(n) > 160 or not n.isprintable() for n in names)
                        or len(set(names)) != len(names)):
                    raise ValueError("模型服务必须声明有效的 models")
                if "context_window" in meta and (type(meta["context_window"]) is not int
                                                 or meta["context_window"] <= 0):
                    raise ValueError("无效的模型上下文长度")
                if meta.get("configurable") and manifest.get("runtime") == "process":
                    raise ValueError("进程插件使用自己的连接配置")
            label = meta.get("label", manifest["name"])
            if not isinstance(label, str) or not 0 < len(label) <= 120 or not label.isprintable():
                raise ValueError("无效的服务名称")
            if meta.keys() - fields:
                raise ValueError(f"未知的服务元数据 {name}")
            meta["label"] = label

    def close(self):
        if self._closed:
            return
        try:
            self._stack.close()
        finally:
            self._closed = True

    def tool(self, name: str, *, description: str = "", parameters: dict[str, Any] | None = None,
             parallel_safe: bool = False):
        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            if (self._sealed or self._closed or not isinstance(name, str) or not SAFE_ID.fullmatch(name)
                    or type(parallel_safe) is not bool or name in self.tools or not callable(func) or not isinstance(description, str)
                    or parameters is not None and not isinstance(parameters, dict)):
                raise ValueError(f"无效或重复的工具 {name}")
            json.dumps(parameters, allow_nan=False)
            self.tools[name] = {
                "name": name,
                "description": description or (func.__doc__ or "").strip(),
                "parameters": parameters or {"type": "object", "properties": {}},
                "handler": func,
                "parallel_safe": parallel_safe,
            }
            return func

        return decorator

    def emit(self, kind: str, payload: dict[str, Any] | None = None) -> None:
        event = {"type": "event", "kind": kind, "payload": payload or {}}
        if self._closed or self._emit is None:
            raise RuntimeError("插件事件通道已关闭")
        self._emit(event)

    def log(self, message: str) -> None:
        print(message, file=sys.stderr, flush=True)


def activate(ctx, manifest, register, start=None, stop=None):
    """Nothing escapes the registration transaction before start and validation succeed."""
    try:
        cleanup = register(ctx)
        if (callable(cleanup) and not any(cleanup is fn for fn, _ in ctx.providers.values())
                and not any(cleanup is tool["handler"] for tool in ctx.tools.values())):
            ctx.on_dispose(cleanup)
        if callable(stop):
            ctx.on_dispose(lambda: stop(ctx))
        if callable(start):
            start(ctx)
        ctx.seal(manifest)
        return ctx
    except BaseException:
        ctx.close()
        raise
