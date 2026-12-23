"""Generic workflow-change, transcript and package-install contracts."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from .schema import ContractError, as_dict, mapping, number, text, text_tuple

CHANGE_KINDS = {"patch", "build", "repair", "distill"}
SOURCE_KINDS = {"git", "local"}
VALIDATION = {"passed", "failed", "pending", "skipped"}
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


@dataclass(frozen=True)
class WorkflowChangeSet:
    workflow_id: str
    base_version: str
    new_version: str
    kind: str
    changed_files: tuple[str, ...] = ()
    diff: str = ""
    checks: tuple[str, ...] = ()
    validation: str = "pending"
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        text(self.workflow_id, "change.workflow_id")
        text(self.base_version, "change.base_version")
        text(self.new_version, "change.new_version")
        if self.kind not in CHANGE_KINDS:
            raise ContractError(f"change.kind must be one of {sorted(CHANGE_KINDS)}")
        object.__setattr__(self, "changed_files", text_tuple(self.changed_files, "change.changed_files"))
        text(self.diff, "change.diff", allow_empty=True)
        object.__setattr__(self, "checks", text_tuple(self.checks, "change.checks"))
        if self.validation not in VALIDATION:
            raise ContractError(f"change.validation must be one of {sorted(VALIDATION)}")
        number(self.created_at, "change.created_at")

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)


@dataclass(frozen=True)
class SessionTranscript:
    id: str
    source: str
    messages: tuple[dict[str, Any], ...] = ()
    actions: tuple[dict[str, Any], ...] = ()
    artifacts: tuple[str, ...] = ()
    redacted: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        text(self.id, "transcript.id")
        text(self.source, "transcript.source")
        for field_name in ("messages", "actions"):
            values = getattr(self, field_name)
            if not isinstance(values, (tuple, list)) or any(not isinstance(item, dict) for item in values):
                raise ContractError(f"transcript.{field_name} must be a list of objects")
            object.__setattr__(self, field_name, tuple(dict(item) for item in values))
        object.__setattr__(self, "artifacts", text_tuple(self.artifacts, "transcript.artifacts"))
        object.__setattr__(self, "metadata", mapping(self.metadata, "transcript.metadata"))

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)


@dataclass(frozen=True)
class PackageSource:
    kind: str
    url: str = ""
    ref: str = ""
    commit: str = ""

    def __post_init__(self) -> None:
        if self.kind not in SOURCE_KINDS:
            raise ContractError(f"source.kind must be one of {sorted(SOURCE_KINDS)}")
        text(self.url, "source.url", allow_empty=self.kind == "local")
        text(self.ref, "source.ref", allow_empty=True)
        text(self.commit, "source.commit", allow_empty=True)

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)


@dataclass(frozen=True)
class InstallReceipt:
    package_id: str
    version: str
    source: PackageSource
    checks: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    installed_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        text(self.package_id, "receipt.package_id")
        if not SAFE_ID.match(self.package_id):
            raise ContractError("receipt.package_id contains unsafe characters")
        text(self.version, "receipt.version")
        if not isinstance(self.source, PackageSource):
            raise ContractError("receipt.source must be PackageSource")
        object.__setattr__(self, "checks", text_tuple(self.checks, "receipt.checks"))
        object.__setattr__(self, "permissions", text_tuple(self.permissions, "receipt.permissions"))
        number(self.installed_at, "receipt.installed_at")

    def to_dict(self) -> dict[str, Any]:
        data = as_dict(self)
        data["source"] = self.source.to_dict()
        return data
