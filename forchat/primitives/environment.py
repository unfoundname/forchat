"""Generic execution environment and secret references."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Literal

from .schema import ContractError, as_dict, integer, mapping, number, text, text_tuple

FILESYSTEM = {"none", "read_only", "workspace", "temp"}
NETWORK = {"none", "loopback", "egress"}
PROCESS = {"none", "child", "all"}
ENV_MODE = {"clean", "inherit"}
LEASE_KINDS = {"server", "storage", "domain", "database", "generic"}
SECRET_KINDS = {"env", "file", "vault", "provider"}


@dataclass(frozen=True)
class IsolationPolicy:
    filesystem: Literal["none", "read_only", "workspace", "temp"] = "workspace"
    network: Literal["none", "loopback", "egress"] = "egress"
    process: Literal["none", "child", "all"] = "child"
    env: Literal["clean", "inherit"] = "clean"
    read_roots: tuple[str, ...] = ()
    write_roots: tuple[str, ...] = ()
    timeout_seconds: float | None = None
    memory_mb: int | None = None

    def __post_init__(self) -> None:
        if self.filesystem not in FILESYSTEM:
            raise ContractError(f"isolation.filesystem must be one of {sorted(FILESYSTEM)}")
        if self.network not in NETWORK:
            raise ContractError(f"isolation.network must be one of {sorted(NETWORK)}")
        if self.process not in PROCESS:
            raise ContractError(f"isolation.process must be one of {sorted(PROCESS)}")
        if self.env not in ENV_MODE:
            raise ContractError(f"isolation.env must be one of {sorted(ENV_MODE)}")
        object.__setattr__(self, "read_roots", text_tuple(self.read_roots, "isolation.read_roots"))
        object.__setattr__(self, "write_roots", text_tuple(self.write_roots, "isolation.write_roots"))
        if self.timeout_seconds is not None:
            object.__setattr__(self, "timeout_seconds", number(self.timeout_seconds, "isolation.timeout_seconds"))
        if self.memory_mb is not None:
            object.__setattr__(self, "memory_mb", integer(self.memory_mb, "isolation.memory_mb", minimum=1))

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "IsolationPolicy":
        return cls(**mapping(data or {}, "isolation"))


class ProjectIsolation(IsolationPolicy):
    """A host-selected policy for project jobs, including their nested commands."""


class LocalDevelopment(IsolationPolicy):
    """A host-selected live checkout. The shell uses the developer's OS account."""


@dataclass(frozen=True)
class SecretRef:
    name: str
    provider: str
    scope: str = ""
    kind: str = "provider"
    expires_at: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        text(self.name, "secret.name")
        text(self.provider, "secret.provider")
        if self.kind not in SECRET_KINDS:
            raise ContractError(f"secret.kind must be one of {sorted(SECRET_KINDS)}")
        text(self.scope, "secret.scope", allow_empty=True)
        object.__setattr__(self, "metadata", mapping(self.metadata, "secret.metadata"))
        if self.expires_at is not None:
            number(self.expires_at, "secret.expires_at")

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SecretRef":
        data = mapping(data, "secret")
        return cls(**data)


@dataclass(frozen=True)
class ResourceBudget:
    tokens: int = 0
    wall_seconds: float = 0.0
    memory_mb: int = 0
    disk_mb: int = 0
    network_bytes: int = 0

    def __post_init__(self) -> None:
        for name in ("tokens", "memory_mb", "disk_mb", "network_bytes"):
            object.__setattr__(self, name, integer(getattr(self, name), f"budget.{name}"))
        object.__setattr__(self, "wall_seconds", number(self.wall_seconds, "budget.wall_seconds"))

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ResourceBudget":
        return cls(**mapping(data, "budget"))


@dataclass(frozen=True)
class DatabaseClone:
    source_ref: str
    target_ref: str
    schema: str = ""
    row_limit: int = 0
    status: str = "pending"
    expires_at: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        text(self.source_ref, "clone.source_ref")
        text(self.target_ref, "clone.target_ref")
        text(self.schema, "clone.schema", allow_empty=True)
        object.__setattr__(self, "row_limit", integer(self.row_limit, "clone.row_limit"))
        if self.status not in {"pending", "running", "ready", "failed", "expired"}:
            raise ContractError("clone.status is invalid")
        object.__setattr__(self, "metadata", mapping(self.metadata, "clone.metadata"))
        if self.expires_at is not None:
            number(self.expires_at, "clone.expires_at")

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)


@dataclass(frozen=True)
class EnvironmentLease:
    id: str
    kind: str
    endpoint: str = ""
    scope: dict[str, Any] = field(default_factory=dict)
    capabilities: tuple[str, ...] = ()
    secret_refs: tuple[str, ...] = ()
    isolation: IsolationPolicy = field(default_factory=IsolationPolicy)
    expires_at: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        text(self.id, "lease.id")
        if self.kind not in LEASE_KINDS:
            raise ContractError(f"lease.kind must be one of {sorted(LEASE_KINDS)}")
        text(self.endpoint, "lease.endpoint", allow_empty=True)
        object.__setattr__(self, "scope", mapping(self.scope, "lease.scope"))
        object.__setattr__(self, "capabilities", text_tuple(self.capabilities, "lease.capabilities"))
        object.__setattr__(self, "secret_refs", text_tuple(self.secret_refs, "lease.secret_refs"))
        object.__setattr__(self, "metadata", mapping(self.metadata, "lease.metadata"))
        if not isinstance(self.isolation, IsolationPolicy):
            raise ContractError("lease.isolation must be IsolationPolicy")
        if self.expires_at is not None:
            number(self.expires_at, "lease.expires_at")

    def expired(self, now: float | None = None) -> bool:
        return self.expires_at is not None and self.expires_at <= (time.time() if now is None else now)

    def to_dict(self) -> dict[str, Any]:
        data = as_dict(self)
        data["isolation"] = self.isolation.to_dict()
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EnvironmentLease":
        data = mapping(data, "lease")
        data = dict(data)
        data["isolation"] = IsolationPolicy.from_dict(data.get("isolation"))
        return cls(**data)
