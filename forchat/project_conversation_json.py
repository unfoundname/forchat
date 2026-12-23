"""Summarize explicitly selected project conversation text without tools."""
from __future__ import annotations

import json
from threading import Lock

from .secrets_runtime import current_secrets, redact_secrets, secret_scope


class SessionThinking:
    """Collect the provider's separate, optional session output without feeding it to the JSON parser."""

    def __init__(self):
        self._lock = Lock()
        self._parts: list[str] = []
        self._secrets: dict[str, str] = {}
        self._size = 0
        self._clipped = False
        self._activity: list[dict] = []

    def collect(self, fragment, provider):
        if not isinstance(fragment, str) or not fragment:
            return
        with self._lock:
            if not self._parts:
                self._secrets = current_secrets()
                key = getattr(getattr(provider, "inner", provider), "api_key", None)
                if isinstance(key, str) and key:
                    self._secrets["session_provider"] = key
            remaining = 512_000 - self._size
            if remaining:
                self._parts.append(fragment[:remaining])
                self._size += min(len(fragment), remaining)
            self._clipped |= len(fragment) > remaining

    def observe(self, entry):
        with self._lock:
            self._activity.append(entry)

    def activity(self):
        with self._lock:
            return list(self._activity)

    @property
    def revision(self):
        with self._lock:
            return self._size + len(self._activity)

    def text(self, *, streaming=False):
        with self._lock:
            text = "".join(self._parts)
            secrets = self._secrets
            clipped = self._clipped
        # A credential may be split between two stream packets. Mask the joined
        # value and withhold a matching unfinished tail in a live snapshot.
        with secret_scope(secrets):
            text = redact_secrets(text)
        if streaming or clipped:
            for secret in secrets.values():
                if len(secret) >= 4:
                    for size in range(min(len(secret) - 1, len(text)), 0, -1):
                        if text.endswith(secret[:size]):
                            text = text[:-size]
                            break
        return text.strip() + ("\n[思考内容过长，已截断]" if clipped else "")


def project_conversation_json(provider, model: str, prompt: str, data: object, *,
                              thinking: SessionThinking | None = None) -> dict:
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
    ]
    parts, size = [], 0
    for packet in provider.stream(model, messages, None):
        for choice in packet.get("choices") or []:
            delta = choice.get("delta") or {}
            if thinking is not None:
                thinking.collect(delta.get("reasoning_content") or delta.get("reasoning"), provider)
            fragment = delta.get("content")
            if isinstance(fragment, str):
                size += len(fragment.encode("utf-8"))
                if size > 64_000:
                    raise ValueError("对话整理结果超出范围")
                parts.append(fragment)
    answer = "".join(parts).strip()
    first, _, rest = answer.partition("\n")
    if first.strip() in ("```json", "```") and rest.endswith("```"):
        answer = rest[:-3].strip()
    result = json.loads(answer)
    if not isinstance(result, dict):
        raise ValueError("对话整理结果必须为 JSON 对象")
    return result
