"""HTTP adapter for local runtime settings."""
from __future__ import annotations

import json
from typing import Any

from .session_request import reject_mutation_request, session_browser_request
from .settings_store import SettingsStore


def settings_get(handler: Any, store: SettingsStore) -> None:
    handler._json(200, store.public())


def settings_post(handler: Any, store: SettingsStore) -> None:
    if not session_browser_request(handler):
        reject_mutation_request(handler, 403, "只允许从本机工作台修改配置")
        return
    length = int(handler.headers.get("Content-Length", "0"))
    try:
        payload = json.loads(handler.rfile.read(length) or b"{}")
    except json.JSONDecodeError:
        handler._json(400, {"error": "invalid json"})
        return
    try:
        if not isinstance(payload, dict):
            raise ValueError("expected JSON object")
        result = store.save(payload)
    except OSError:
        handler._json(503, {"error": "无法写入本机设置，已保留原配置"})
        return
    except ValueError as exc:
        handler._json(400, {"error": str(exc)})
        return
    handler._json(200, result)
