"""Minimal Prometheus text response helper."""
from __future__ import annotations

from typing import Any


def serve_metrics(handler: Any, manager: Any, triggers: Any = None) -> None:
    body = manager.metrics_text()
    if triggers is not None:
        body += triggers.metrics_text()
    encoded = body.encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
    handler.send_header("Content-Length", str(len(encoded)))
    handler.end_headers()
    handler.wfile.write(encoded)
