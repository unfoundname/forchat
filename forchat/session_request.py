"""Transport checks shared by session and project mutation routes."""
from __future__ import annotations

import json
from time import monotonic
from typing import Any


_MAX_PREFERENCE_BODY = 1024


def session_browser_request(handler: Any) -> bool:
    origin = handler.headers.get("Origin")
    site = handler.headers.get("Sec-Fetch-Site")
    if site and site not in ("same-origin", "none"):
        return False
    if origin:
        return origin.lower() in (
            f"http://{handler.headers.get('Host', '').lower()}",
            f"https://{handler.headers.get('Host', '').lower()}",
        )
    return True


def reject_mutation_request(handler: Any, status: int, error: str, *, maximum: int = _MAX_PREFERENCE_BODY) -> None:
    """Close a refused mutation after a short, bounded discard of known body bytes."""
    handler.close_connection = True
    lengths = handler.headers.get_all("Content-Length", [])
    if len(lengths) == 1 and not handler.headers.get("Transfer-Encoding"):
        length = lengths[0].strip()
        if length.isascii() and length.isdecimal() and len(length) <= len(str(maximum)):
            remaining = int(length)
            if 0 < remaining <= maximum:
                connection = handler.connection
                previous = connection.gettimeout()
                deadline = monotonic() + 0.05
                # Closing with unread bytes can reset a just-written HTTP response on Windows.
                try:
                    while remaining and (timeout := deadline - monotonic()) > 0:
                        connection.settimeout(timeout)
                        chunk = handler.rfile.read1(min(remaining, 8192))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                except OSError:
                    pass
                finally:
                    connection.settimeout(previous)
    handler._json(status, {"error": error})


def preference_request(handler: Any, error: str, *, maximum: int = _MAX_PREFERENCE_BODY) -> dict:
    size = int(handler.headers.get("Content-Length", "0"))
    if not 0 < size <= maximum:
        handler.close_connection = True
        raise ValueError(error)
    payload = json.loads(handler.rfile.read(size))
    if not isinstance(payload, dict):
        raise ValueError(error)
    return payload
