"""Resolve provider identities once per run, or once per new manual terminal."""

from __future__ import annotations

import os
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, replace
from types import MappingProxyType
from weakref import finalize

from .providers.response_socket import conversation
from .providers.retry import RetryProvider
from .services import Binding, ServiceUnavailable


def catalogue():
    from .plugin_runtime import services

    return services()


def model_binding(profile=None, *, attempts=2, directory=None, provider_id=None):
    """Only endpoint adapters receive the credentials for the exact selected profile."""
    directory = directory or catalogue()
    key = profile["id"] if profile else provider_id
    ref = directory.resolve("model", key)
    if (
        profile
        and profile.get("managed")
        and (profile["version"], profile.get("revision")) != (ref.version, ref.revision)
    ):
        raise ServiceUnavailable("初始化期间模型插件已变化，请核对后重试。")
    if ref.metadata.get("configurable"):
        if profile is None and key is not None:
            from .chat_providers import get_chat_provider

            profile = get_chat_provider({}, ref.provider, directory)
        options = (
            {"base_url": profile["base_url"], "api_key": profile.get("api_key"), "protocol": ref.provider}
            if profile
            else {}
        )
    else:
        options = {"id": ref.provider, "models": list(ref.metadata["models"])}
    return ModelClient(ref, options, attempts)


class ModelClient(RetryProvider):
    """A live model generation. Never reroute a failed call to a new provider."""

    def __init__(self, binding, options, attempts):
        inner = binding(deepcopy(options))
        if not callable(getattr(inner, "stream", None)):
            raise ValueError(f"模型服务 {binding.provider} 没有 stream 方法")
        super().__init__(inner, attempts=attempts)
        self.binding = binding
        self.name = binding.provider
        self._options = options
        # Only a concrete endpoint exposes resolved defaults. A zero-argument
        # adapter can implement the model protocol without carrying credentials.
        if (
            binding.metadata.get("configurable")
            and not options
            and hasattr(inner, "base_url")
            and hasattr(inner, "api_key")
        ):
            self._options = {
                "api_key": inner.api_key,
                "base_url": inner.base_url,
                "protocol": binding.provider,
            }
        self._active: ContextVar[ModelClient | None] = ContextVar("worker_model_client", default=None)
        self._release = None
        if callable(close := getattr(inner, "close", None)):

            def release():
                with suppress(Exception):
                    close()

            # Short-lived clients must not accumulate until the plugin is unloaded.
            finalizer = finalize(self, release)
            detach = binding.watch(finalizer)
            self._release = (finalize(self, detach), finalizer)

    def close(self):
        if self._release:
            for release in self._release:
                release()

    @contextmanager
    def worker_session(self):
        """Share a frozen route, never the mutable conversation state of an adapter."""
        client = ModelClient(self.binding, self._options, self.attempts)
        token = self._active.set(client)
        try:
            with conversation():
                yield
        finally:
            self._active.reset(token)
            client.close()

    def stream(self, model, messages, tools=None):
        self.binding.check()
        if client := self._active.get():
            yield from client.stream(model, messages, tools)
        else:
            yield from super().stream(model, messages, tools)

    def transport(self, model, factory=None, *, configured=False):
        """An HTTP subprocess is meaningful only for an adapter that supports that transport."""
        if self.binding.metadata.get("configurable") and factory:
            child = factory(model)
            if child is not None:
                if configured:
                    child.bind_provider(self.inner)

                def isolated(messages, tools, stop):
                    self.binding.check()
                    return child(messages, tools, stop)

                return isolated
        if not callable(getattr(self.inner, "stream_with_cancel", None)):
            return None

        def direct(messages, tools, stop):
            self.binding.check()
            return (self._active.get() or self).inner.stream_with_cancel(model, messages, tools, stop)

        return direct


def model_transport(provider, model, factory=None, *, configured=False):
    if isinstance(provider, ModelClient):
        return provider.transport(model, factory, configured=configured)
    return factory(model) if factory else None


@dataclass(frozen=True)
class WorkerServices:
    terminal: Binding
    compression: Binding
    agent_loop: Binding
    tool_pipeline: tuple[Binding, ...] = ()
    tools: frozenset[str] | None = None

    def snapshot(self):
        result = {ref.service: ref.identity() for ref in (self.terminal, self.compression, self.agent_loop)}
        if self.tools is not None:
            result["tools"] = sorted(self.tools)
        if self.tool_pipeline:
            result["tool_pipeline"] = [item.identity() for item in self.tool_pipeline]
        return result


@dataclass(frozen=True)
class RuntimeProviders:
    default: WorkerServices
    templates: MappingProxyType

    @property
    def terminal(self):
        return self.default.terminal

    @property
    def compression(self):
        return self.default.compression

    def for_worker(self, workflow, template):
        return self.templates.get((workflow, template), self.default)

    def snapshot(self):
        result = self.default.snapshot()
        if self.templates:
            result["templates"] = {}
            for (flow, name), services in self.templates.items():
                result["templates"].setdefault(flow, {})[name] = services.snapshot()
        return result


def selection(data=None, directory=None):
    directory = directory or catalogue()
    saved = (data or {}).get("service_providers", {})
    return {
        key: saved.get(key) or os.getenv("FORCHAT_" + key.upper() + "_PROVIDER") or directory.default_id(key)
        for key in ("terminal", "compression")
    }


def terminal_binding(data=None, directory=None):
    directory = directory or catalogue()
    return directory.resolve("terminal", selection(data, directory)["terminal"])


def worker_settings(data, directory):
    saved = data.get("worker_services", {})
    return {
        "default": {"agent_loop": directory.default_id("agent_loop"), **saved.get("default", {})},
        "templates": saved.get("templates", {}),
    }


def _resolve(directory, row, allowed):
    if not isinstance(row, dict) or row.keys() - allowed:
        raise ValueError("未知的 Worker 服务配置")
    row = dict(row)
    result: dict = {}
    if "tools" in row:
        tools = row.pop("tools")
        if (
            not isinstance(tools, list)
            or any(not isinstance(x, str) or not x for x in tools)
            or len(set(tools)) != len(tools)
            or "report" not in tools
        ):
            raise ValueError("工具范围须包含 report，且工具名不可重复")
        result["tools"] = frozenset(tools)
    if "tool_pipeline" in row:
        chain = row.pop("tool_pipeline")
        if (
            not isinstance(chain, list)
            or any(not isinstance(x, str) or not x for x in chain)
            or len(set(chain)) != len(chain)
        ):
            raise ValueError("工具管线需要按顺序列出不重复的插件 ID")
        result["tool_pipeline"] = tuple(directory.resolve("tool_pipeline", key) for key in chain)
    if any(not isinstance(name, str) or not name for name in row.values()):
        raise ValueError("请选择具体的服务提供方")
    result.update({kind: directory.resolve(kind, name) for kind, name in row.items()})
    return result


def worker_bindings(directory, config, *, workflow=None):
    from .workflow_package import SAFE_ID

    if not isinstance(config, dict) or config.keys() - {"default", "templates"}:
        raise ValueError("Worker 服务配置无效")
    yield None, _resolve(directory, config.get("default", {}), {"agent_loop", "tool_pipeline"})
    templates = config.get("templates", {})
    if not isinstance(templates, dict):
        raise ValueError("请按工作流和模板分配服务")
    for flow, roles in templates.items():
        if not isinstance(flow, str) or not SAFE_ID.fullmatch(flow) or not isinstance(roles, dict):
            raise ValueError("工作流编号无效")
        if workflow is not None and workflow.name != flow:
            continue
        for key, row in roles.items():
            if not isinstance(key, str) or not SAFE_ID.fullmatch(key):
                raise ValueError("Worker 模板编号无效")
            if workflow is None or key in workflow.workers:
                yield (
                    (flow, key),
                    _resolve(
                        directory, row, {"agent_loop", "terminal", "compression", "tool_pipeline", "tools"}
                    ),
                )


def bind_services(data=None, *, directory=None, snapshot=None, workflow=None):
    directory = directory or catalogue()
    chosen = selection(data, directory)
    config = worker_settings(data or {}, directory)
    bindings = dict(worker_bindings(directory, config, workflow=workflow))
    defaults = WorkerServices(**_resolve(directory, chosen, set(chosen)), **bindings.pop(None))
    result = RuntimeProviders(
        defaults, MappingProxyType({k: replace(defaults, **v) for k, v in bindings.items()})
    )
    if snapshot is not None:
        if not isinstance(snapshot, dict):
            raise ValueError("运行的服务记录不完整")
        current = result.snapshot()
        if (
            set(snapshot) == {"terminal", "compression"}
            and not result.templates
            and defaults.agent_loop.provider == "react"
        ):
            current.pop("agent_loop")  # Older runs had only the stock loop.
        if snapshot != current:
            raise ServiceUnavailable("运行所用服务或模板分配已变化，请核对执行端的服务配置。")
    return result


def public_services(data, directory=None):
    directory = directory or catalogue()
    choices = selection(data, directory)
    return {
        "service_providers": choices,
        "worker_services": worker_settings(data, directory),
        "service_options": {
            kind: directory.catalog(kind) for kind in (*choices, "agent_loop", "tool_pipeline")
        },
    }
