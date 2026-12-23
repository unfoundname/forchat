"""Generic async jobs, evidence and release contracts."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .schema import ContractError, as_dict, integer, mapping, number, text, text_tuple

JOB_STATUS = {"pending", "running", "succeeded", "failed", "cancelled"}
GATE_STATUS = {"pass", "fail", "skip"}
DEPLOY_STRATEGY = {"direct", "rolling", "canary", "blue_green"}


def _validate_status(value: str, field_name: str, allowed: set[str]) -> None:
    if value not in allowed:
        raise ContractError(f"{field_name} must be one of {sorted(allowed)}")


@dataclass(frozen=True)
class ExternalJob:
    id: str
    kind: str
    status: str = "pending"
    progress: float = 0.0
    result: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    retries: int = 0
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        text(self.id, "job.id")
        text(self.kind, "job.kind")
        _validate_status(self.status, "job.status", JOB_STATUS)
        progress = number(self.progress, "job.progress")
        if progress > 1.0:
            raise ContractError("job.progress must be <= 1")
        object.__setattr__(self, "progress", progress)
        object.__setattr__(self, "result", mapping(self.result, "job.result"))
        object.__setattr__(self, "metadata", mapping(self.metadata, "job.metadata"))
        integer(self.retries, "job.retries")
        number(self.created_at, "job.created_at")
        number(self.updated_at, "job.updated_at")
        if self.error is not None:
            text(self.error, "job.error", allow_empty=True)

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)


@dataclass(frozen=True)
class UploadSession:
    id: str
    target: str
    url: str
    method: str = "PUT"
    parts: tuple[dict[str, Any], ...] = ()
    expires_at: float | None = None
    completed: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        text(self.id, "upload.id")
        text(self.target, "upload.target")
        text(self.url, "upload.url")
        text(self.method, "upload.method")
        if self.method not in {"PUT", "POST"}:
            raise ContractError("upload.method must be PUT or POST")
        if not isinstance(self.parts, (tuple, list)) or any(not isinstance(item, dict) for item in self.parts):
            raise ContractError("upload.parts must be a list of objects")
        object.__setattr__(self, "parts", tuple(dict(item) for item in self.parts))
        object.__setattr__(self, "metadata", mapping(self.metadata, "upload.metadata"))
        if self.expires_at is not None:
            number(self.expires_at, "upload.expires_at")

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)


@dataclass(frozen=True)
class Evidence:
    id: str
    kind: str
    status: str
    command: str = ""
    exit_code: int | None = None
    summary: str = ""
    paths: tuple[str, ...] = ()
    checksum: str = ""
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        text(self.id, "evidence.id")
        text(self.kind, "evidence.kind")
        _validate_status(self.status, "evidence.status", GATE_STATUS)
        text(self.command, "evidence.command", allow_empty=True)
        text(self.summary, "evidence.summary", allow_empty=True)
        object.__setattr__(self, "paths", text_tuple(self.paths, "evidence.paths"))
        text(self.checksum, "evidence.checksum", allow_empty=True)
        if self.exit_code is not None and (isinstance(self.exit_code, bool) or not isinstance(self.exit_code, int)):
            raise ContractError("evidence.exit_code must be an integer or None")
        number(self.created_at, "evidence.created_at")

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)


@dataclass(frozen=True)
class GateResult:
    name: str
    status: str
    evidence_ids: tuple[str, ...] = ()
    reason: str = ""

    def __post_init__(self) -> None:
        text(self.name, "gate.name")
        _validate_status(self.status, "gate.status", GATE_STATUS)
        object.__setattr__(self, "evidence_ids", text_tuple(self.evidence_ids, "gate.evidence_ids"))
        text(self.reason, "gate.reason", allow_empty=True)

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)


@dataclass(frozen=True)
class EvidenceBundle:
    id: str
    release_id: str
    items: tuple[Evidence, ...] = ()
    gates: tuple[GateResult, ...] = ()
    verdict: str = "skip"
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        text(self.id, "bundle.id")
        text(self.release_id, "bundle.release_id")
        if any(not isinstance(item, Evidence) for item in self.items):
            raise ContractError("bundle.items must be Evidence objects")
        if any(not isinstance(item, GateResult) for item in self.gates):
            raise ContractError("bundle.gates must be GateResult objects")
        _validate_status(self.verdict, "bundle.verdict", GATE_STATUS)
        number(self.created_at, "bundle.created_at")

    def to_dict(self) -> dict[str, Any]:
        data = as_dict(self)
        data["items"] = [item.to_dict() for item in self.items]
        data["gates"] = [item.to_dict() for item in self.gates]
        return data


@dataclass(frozen=True)
class RollbackPoint:
    id: str
    target: str
    ref: str
    created_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        text(self.id, "rollback.id")
        text(self.target, "rollback.target")
        text(self.ref, "rollback.ref")
        number(self.created_at, "rollback.created_at")
        object.__setattr__(self, "metadata", mapping(self.metadata, "rollback.metadata"))

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)


@dataclass(frozen=True)
class DeploymentPlan:
    target: str
    strategy: str = "direct"
    steps: tuple[str, ...] = ()
    rollback: RollbackPoint | None = None

    def __post_init__(self) -> None:
        text(self.target, "deploy.target")
        if self.strategy not in DEPLOY_STRATEGY:
            raise ContractError(f"deploy.strategy must be one of {sorted(DEPLOY_STRATEGY)}")
        object.__setattr__(self, "steps", text_tuple(self.steps, "deploy.steps"))
        if self.rollback is not None and not isinstance(self.rollback, RollbackPoint):
            raise ContractError("deploy.rollback must be RollbackPoint or None")

    def to_dict(self) -> dict[str, Any]:
        data = as_dict(self)
        data["rollback"] = self.rollback.to_dict() if self.rollback else None
        return data


@dataclass(frozen=True)
class ReleaseManifest:
    id: str
    version: str
    commit: str
    evidence_id: str = ""
    gates: tuple[GateResult, ...] = ()
    deployment: DeploymentPlan | None = None
    artifacts: tuple[str, ...] = ()
    created_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        text(self.id, "release.id")
        text(self.version, "release.version")
        text(self.commit, "release.commit")
        text(self.evidence_id, "release.evidence_id", allow_empty=True)
        if any(not isinstance(item, GateResult) for item in self.gates):
            raise ContractError("release.gates must be GateResult objects")
        if self.deployment is not None and not isinstance(self.deployment, DeploymentPlan):
            raise ContractError("release.deployment must be DeploymentPlan or None")
        object.__setattr__(self, "artifacts", text_tuple(self.artifacts, "release.artifacts"))
        object.__setattr__(self, "metadata", mapping(self.metadata, "release.metadata"))
        number(self.created_at, "release.created_at")

    def to_dict(self) -> dict[str, Any]:
        data = as_dict(self)
        data["gates"] = [item.to_dict() for item in self.gates]
        data["deployment"] = self.deployment.to_dict() if self.deployment else None
        return data


@dataclass(frozen=True)
class DecisionRecord:
    id: str
    question: str
    chosen: str
    reason: str = ""
    alternatives: tuple[str, ...] = ()
    impact: str = ""
    followup: str = ""
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        text(self.id, "decision.id")
        text(self.question, "decision.question")
        text(self.chosen, "decision.chosen")
        text(self.reason, "decision.reason", allow_empty=True)
        object.__setattr__(self, "alternatives", text_tuple(self.alternatives, "decision.alternatives"))
        text(self.impact, "decision.impact", allow_empty=True)
        text(self.followup, "decision.followup", allow_empty=True)
        number(self.created_at, "decision.created_at")

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)
