"""Host-owned service definitions and named, revocable provider bindings."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from threading import RLock
from typing import Callable


class ServiceUnavailable(ValueError):
    """A requested provider is missing, ambiguous or has been unloaded."""


@dataclass(eq=False)
class Binding:
    service: str
    provider: str
    version: str
    metadata: dict
    _handler: Callable = field(repr=False)
    revision: str = ""
    _active: bool = field(default=True, init=False)
    _cleanups: set = field(default_factory=set, init=False, repr=False)
    _lock: RLock = field(default_factory=RLock, init=False, repr=False)

    def check(self):
        if not self._active:
            raise ServiceUnavailable(f"服务 {self.service}:{self.provider} 已停用，请重新选择。")

    def __call__(self, request):
        self.check()
        return self._handler(request)

    def watch(self, release):
        """Tie a live resource to its originating generation and allow early release."""
        with self._lock:
            self.check()
            self._cleanups.add(release)

        def detach():
            with self._lock:
                self._cleanups.discard(release)
        return detach

    def invalidate(self):
        with self._lock:
            self._active = False
            callbacks = list(self._cleanups)
            self._cleanups.clear()
        for callback in callbacks:
            try:
                callback()
            except Exception:
                # One failed disposer must not keep the others live.
                continue

    def identity(self):
        return {"id":self.provider, "version":self.version, **({"revision":self.revision} if self.revision else {})}

    def public(self):
        return {"id": self.provider, "version": self.version, **deepcopy(self.metadata)}


class Services:
    """One namespace for built-in, trusted and process providers.

    Configuration chooses from this catalogue. No application-level registration
    changes a previous binding or implicitly replaces a configured provider.
    """

    def __init__(self):
        self._items: dict[tuple[str, str], Binding] = {}
        self._defaults: dict[str, str] = {}
        self._lock = RLock()

    def publish(self, owner, version, providers, *, defaults=(), revision=""):
        group = {(kind, owner): Binding(kind, owner, version, deepcopy(meta), handler, revision)
                 for kind, (handler, meta) in providers.items()}
        with self._lock:
            if self._items.keys() & group.keys():
                raise ValueError(f"插件 {owner} 重复注册服务")
            if not set(defaults) <= providers.keys() or any(self._defaults.get(k, owner) != owner for k in defaults):
                raise ValueError("默认服务不存在或已有默认实现")
            self._items.update(group)
            self._defaults.update(dict.fromkeys(defaults, owner))

    def withdraw(self, owner):
        with self._lock:
            bound = [self._items.pop(key) for key in list(self._items) if key[1] == owner]
        for binding in bound:
            binding.invalidate()

    def default_id(self, service):
        """Keep explicit defaults reserved while offline. Do not reroute to another plugin."""
        with self._lock:
            return self._defaults.get(service)

    def clear_defaults(self):
        with self._lock:
            self._defaults.clear()

    def resolve(self, service: str, provider: str | None = None) -> Binding:
        with self._lock:
            if provider is None:
                provider = self._defaults.get(service)
                if not provider:
                    choices = [name for kind, name in self._items if kind == service]
                    if len(choices) > 1:
                        raise ServiceUnavailable(f"服务 {service} 有多个实现，请指定插件 ID。")
                    provider = next(iter(choices), None)
            if not isinstance(provider, str) or (service, provider) not in self._items:
                raise ServiceUnavailable(f"找不到可用的服务 {service}:{provider or 'default'}")
            return self._items[service, provider]

    def dependencies(self, requires):
        result = {}
        for alias, target in requires.items():
            service, _, provider = target.partition(":")
            result[alias] = self.resolve(service, provider or None)
        return result

    def catalog(self, service=None):
        with self._lock:
            return [dict(binding.public(), service=kind, default=self._defaults.get(kind) == name)
                    for (kind, name), binding in self._items.items() if service is None or service == kind]
