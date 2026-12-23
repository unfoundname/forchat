"""Tiny stdio MCP server shared by local ForChat extensions."""
from __future__ import annotations

import json
import sys
from typing import Callable


def ok(text: object, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": str(text)}], "isError": is_error}


def serve(name: str, version: str, tools: list[dict], handler: Callable[[str, dict], dict]) -> int:
    protocol = "2024-11-05"

    def dispatch(msg: dict):
        method = msg.get("method")
        if method == "initialize":
            return {"protocolVersion": protocol, "capabilities": {"tools": {}},
                    "serverInfo": {"name": name, "version": version}}
        if method in ("notifications/initialized", "ping"):
            return None if method.startswith("notifications") else {}
        if method == "tools/list":
            return {"tools": tools}
        if method == "tools/call":
            params = msg.get("params") or {}
            return handler(str(params.get("name") or ""), params.get("arguments") or {})
        raise ValueError(f"unsupported method: {method}")

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            print(f"bad message: {exc}", file=sys.stderr)
            continue
        rid = msg.get("id")
        try:
            result = dispatch(msg)
        except Exception as exc:  # noqa: BLE001
            if rid is not None:
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid,
                                             "error": {"code": -32603, "message": str(exc)}}) + "\n")
                sys.stdout.flush()
            continue
        if rid is not None and result is not None:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result},
                                        ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
