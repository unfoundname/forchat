"""In-memory, scoped secret broker.

Values never enter prompts or logs. Tools receive short-lived handles and the
broker resolves them only at the boundary that needs the secret.
"""
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class SecretLease:
    handle: str
    name: str
    scope: str
    expires_at: float


class SecretBroker:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._values: dict[str, str] = {}
        self._leases: dict[str, SecretLease] = {}

    def put(self, name: str, value: str, *, scope: str = "") -> None:
        if not name or not value:
            raise ValueError("secret name and value are required")
        self._values[name] = value

    def lease(self, name: str, *, scope: str = "", ttl_seconds: float = 300) -> SecretLease:
        if name not in self._values:
            raise KeyError(name)
        handle = secrets.token_urlsafe(18)
        lease = SecretLease(handle=handle, name=name, scope=scope,
                            expires_at=self._clock() + max(1.0, ttl_seconds))
        self._leases[handle] = lease
        return lease

    def resolve(self, handle: str, *, scope: str = "") -> str:
        lease = self._leases.get(handle)
        if lease is None or lease.expires_at <= self._clock() or lease.scope != scope:
            raise PermissionError("secret lease is invalid or expired")
        return self._values[lease.name]

    def revoke(self, handle: str) -> bool:
        return self._leases.pop(handle, None) is not None

    def __repr__(self) -> str:
        return f"SecretBroker(leases={len(self._leases)})"
