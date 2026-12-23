"""Generic worker and evaluation contracts.

These are capability contracts, not a page-review domain model. Tools and
workers decide what they evaluate; the core only records the shape.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .schema import ContractError, as_dict, mapping, number, text, text_tuple

VERDICTS = {"pass", "fail", "skip"}


@dataclass(frozen=True)
class EvalFixture:
    id: str
    input: dict[str, Any] = field(default_factory=dict)
    expected: dict[str, Any] = field(default_factory=dict)
    tags: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        text(self.id, "fixture.id")
        object.__setattr__(self, "input", mapping(self.input, "fixture.input"))
        object.__setattr__(self, "expected", mapping(self.expected, "fixture.expected"))
        object.__setattr__(self, "tags", text_tuple(self.tags, "fixture.tags"))
        object.__setattr__(self, "metadata", mapping(self.metadata, "fixture.metadata"))

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EvalFixture":
        if not isinstance(data, dict):
            raise ContractError("fixture must be an object")
        return cls(**data)


@dataclass(frozen=True)
class EvalResult:
    fixture_id: str
    score: float
    verdict: str
    evidence: tuple[str, ...] = ()
    metrics: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def __post_init__(self) -> None:
        text(self.fixture_id, "result.fixture_id")
        score = number(self.score, "result.score")
        if score > 1.0:
            raise ContractError("result.score must be <= 1")
        object.__setattr__(self, "score", score)
        if self.verdict not in VERDICTS:
            raise ContractError(f"result.verdict must be one of {sorted(VERDICTS)}")
        object.__setattr__(self, "evidence", text_tuple(self.evidence, "result.evidence"))
        object.__setattr__(self, "metrics", mapping(self.metrics, "result.metrics"))
        if self.error is not None:
            text(self.error, "result.error")

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)


@dataclass(frozen=True)
class Evaluation:
    subject: str
    score: float
    verdict: str
    evaluator: str = ""
    evidence: tuple[str, ...] = ()
    metrics: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        text(self.subject, "evaluation.subject")
        score = number(self.score, "evaluation.score")
        if score > 1.0:
            raise ContractError("evaluation.score must be <= 1")
        object.__setattr__(self, "score", score)
        if self.verdict not in VERDICTS:
            raise ContractError(f"evaluation.verdict must be one of {sorted(VERDICTS)}")
        text(self.evaluator, "evaluation.evaluator", allow_empty=True)
        object.__setattr__(self, "evidence", text_tuple(self.evidence, "evaluation.evidence"))
        object.__setattr__(self, "metrics", mapping(self.metrics, "evaluation.metrics"))
        number(self.created_at, "evaluation.created_at")

    def to_dict(self) -> dict[str, Any]:
        return as_dict(self)
