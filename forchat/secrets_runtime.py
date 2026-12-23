"""Short-lived secret injection for the execution boundary.

Values are held only in a ContextVar and copied into child environments. They
are never appended to prompts or run events; only names are audited.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator, Mapping

_CURRENT: ContextVar[dict[str, str]] = ContextVar("forchat_secrets", default={})


def current_secrets() -> dict[str, str]:
    return dict(_CURRENT.get())


def redact_secrets(text: str) -> str:
    result = str(text)
    for value in sorted(current_secrets().values(), key=len, reverse=True):
        if len(value) >= 4:
            result = result.replace(value, "«redacted»")
    return result


@contextmanager
def secret_scope(values: Mapping[str, str] | None) -> Iterator[None]:
    token = _CURRENT.set(dict(values or {}))
    try:
        yield
    finally:
        _CURRENT.reset(token)
