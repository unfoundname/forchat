"""Small, dependency-free helpers shared by core contracts."""
from __future__ import annotations

from dataclasses import asdict
from typing import Any


class ContractError(ValueError):
    """A primitive payload is malformed or unsafe to accept."""


def as_dict(value: Any) -> dict[str, Any]:
    return asdict(value)


def text(value: Any, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ContractError(f"{field} must be a string")
    if not allow_empty and not value.strip():
        raise ContractError(f"{field} must not be empty")
    return value


def text_tuple(value: Any, field: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)) or any(not isinstance(item, str) or not item for item in value):
        raise ContractError(f"{field} must be a list of non-empty strings")
    return tuple(value)


def mapping(value: Any, field: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ContractError(f"{field} must be an object")
    return dict(value)


def number(value: Any, field: str, *, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContractError(f"{field} must be a number")
    if value < minimum:
        raise ContractError(f"{field} must be >= {minimum}")
    return float(value)


def integer(value: Any, field: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ContractError(f"{field} must be an integer")
    if value < minimum:
        raise ContractError(f"{field} must be >= {minimum}")
    return value
