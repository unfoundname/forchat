"""Versioned TriggerEvent schema and validation helpers.

The JSON file in ``forchat/schemas`` is the public contract. This module only
uses the standard library so plugins and tests do not need jsonschema.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1"
STATUSES = ("waiting", "queued", "processing", "done", "failed")
SCHEMA_PATH = Path(__file__).with_name("schemas") / "trigger_event_v1.json"
MAX_PAYLOAD_BYTES = 256_000


class EventValidationError(ValueError):
    pass


def schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def normalize_ingest(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise EventValidationError("payload must be an object")
    kind = payload.get("type")
    if not isinstance(kind, str) or not kind.strip() or len(kind) > 64:
        raise EventValidationError("type is required (1..64 chars)")
    source = str(payload.get("source") or "").strip() or "plugin"
    if len(source) > 128:
        raise EventValidationError("source must be <= 128 chars")
    try:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise EventValidationError("payload must be JSON serializable") from exc
    if len(encoded) > MAX_PAYLOAD_BYTES:
        raise EventValidationError("payload is too large")
    return dict(payload)


def validate_event(event: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(event, dict):
        raise EventValidationError("event must be an object")
    for field in ("id", "plugin_id", "source", "type", "payload", "status", "created_at"):
        if field not in event:
            raise EventValidationError(f"event.{field} is required")
    if event.get("schema_version") != SCHEMA_VERSION:
        raise EventValidationError("unsupported schema_version")
    if not str(event["id"]).startswith("evt-"):
        raise EventValidationError("invalid event id")
    if event["status"] not in STATUSES:
        raise EventValidationError("invalid status")
    if not isinstance(event["payload"], dict):
        raise EventValidationError("event.payload must be an object")
    return event
