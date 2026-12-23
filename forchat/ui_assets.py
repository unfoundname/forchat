"""Serve the external workbench build on the API's own origin."""
from __future__ import annotations

import mimetypes
import os
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit


WORKBENCH = Path(__file__).resolve().parents[2] / "front" / "workbench"


def ui_root() -> Path:
    override = os.environ.get("FORCHAT_UI_ROOT")
    return (Path(override) if override else WORKBENCH / "dist-forchat").resolve()


def serve_ui(handler: Any, path: str) -> bool:
    if path != "/ui" and not path.startswith("/ui/"):
        return False
    if path == "/ui":
        query = urlsplit(handler.path).query
        handler.send_response(307)
        handler.send_header("Location", "/ui/" + ("?" + query if query else ""))
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return True
    root = ui_root()
    relative = unquote(path[4:]) or "index.html"
    if (relative != "index.html" and not relative.startswith("assets/")) or any(
        part in ("", ".", "..") or any(c in part for c in "\\:\x00") for part in relative.split("/")
    ):
        handler._json(404, {"error": "ui asset not found"})
        return True
    target = (root / relative).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        handler._json(404, {"error": "ui asset not found"})
        return True
    body = target.read_bytes()
    content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
        content_type += "; charset=utf-8"
    handler.send_response(200)
    if relative == "index.html":
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Security-Policy", "frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)
    return True
