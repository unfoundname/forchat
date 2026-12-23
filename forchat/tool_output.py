"""Optional JSON value alongside a tool's human-readable, backwards-compatible response."""

from __future__ import annotations

import json
from typing import Any

from .secrets_runtime import redact_secrets


class ToolOutput(str):
    """Text by default. The value travels to the journal, observers and program callers only."""

    value: Any

    def __new__(cls, content: str, value):
        result = super().__new__(cls, content)
        # Copy before hooks can mutate application objects. Only JSON data crosses the boundary.
        result.value = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
        return result

    def __getnewargs__(self):
        return str(self), self.value


def as_output(value):
    if isinstance(value, ToolOutput):
        return value
    if isinstance(value, (dict, list)):
        return ToolOutput(json.dumps(safe_value(value), ensure_ascii=False, allow_nan=False), value)
    return str(value)


def safe_value(value):
    """Redact each key and string before encoding. Escapes must not hide a secret."""
    if isinstance(value, str):
        return (
            redact_secrets(value)
            .encode("utf-16-le", errors="surrogatepass")
            .decode("utf-16-le", errors="replace")
        )
    if isinstance(value, dict):
        return {safe_value(k): safe_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe_value(x) for x in value]
    return value
