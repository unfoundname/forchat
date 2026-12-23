"""HTTP adapter for short-lived secret handles.

The value is accepted only by this local endpoint and is never returned. Runs
receive handles, and the broker resolves them only inside the execution scope.
"""
from __future__ import annotations

import json
from typing import Any

from .primitives import SecretBroker
from .session_request import preference_request


def secrets_post(handler: Any, broker: SecretBroker) -> None:
    length = int(handler.headers.get("Content-Length", "0"))
    try:
        payload = json.loads(handler.rfile.read(length) or b"{}")
    except json.JSONDecodeError:
        handler._json(400, {"error": "invalid json"})
        return
    name = str(payload.get("name") or "").strip()
    value = str(payload.get("value") or "")
    scope = str(payload.get("scope") or "run")
    if not name or not value:
        handler._json(400, {"error": "name and value are required"})
        return
    try:
        ttl = min(86400.0, max(1.0, float(payload.get("ttl_seconds") or 3600)))
    except (TypeError, ValueError):
        handler._json(400, {"error": "ttl_seconds must be a number"})
        return
    broker.put(name, value, scope=scope)
    lease = broker.lease(name, scope=scope, ttl_seconds=ttl)
    handler._json(201, {
        "handle": lease.handle,
        "name": lease.name,
        "scope": lease.scope,
        "expires_at": lease.expires_at,
    })


def secrets_delete(handler: Any, broker: SecretBroker, handle: str) -> None:
    # Older desktop clients send an empty JSON object on this action.
    if handler.headers.get("Content-Length", "0") != "0":
        try:
            preference_request(handler, "无效的撤销请求")
        except ValueError:
            handler.close_connection = True
            handler._json(400, {"error": "无效的撤销请求"})
            return
    revoked = broker.revoke(handle)
    handler._json(200 if revoked else 404, {"handle": handle, "revoked": revoked})


def try_secrets_post(handler: Any, path: str, broker: SecretBroker) -> bool:
    if path == "/secrets":
        secrets_post(handler, broker)
        return True
    if path.startswith("/secrets/") and path.endswith("/revoke"):
        secrets_delete(handler, broker, path.split("/")[2])
        return True
    return False
