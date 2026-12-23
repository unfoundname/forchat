"""Follow the durable run journal from either HTTP event stream."""
from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .primitives.event_bus import wait
from .primitives.store import EventLog, appended_events
from .primitives.store import journal_manifest as journal_manifest
from .runs import run_finish_is_current


def journal_continues(previous: dict, files: dict, *, offsets: dict | None = None) -> bool:
    # Rotation retains the active inode. Removal, truncation or an equal-length
    # rewrite invalidates projections that consumed the old bytes.
    for key, (old_size, old_time) in previous.items():
        if key not in files:
            return False
        size, modified = files[key]
        if size < old_size or size == old_size and modified != old_time:
            return False
    return not offsets or all(key in files and 0 <= offset <= files[key][0] for key, offset in offsets.items())


def _follow_records(
    root: Path, *, after: int = 0, since: float | None = None, timeout: float | None = None,
    flush: Callable[[], None] | None = None, executor_status: Callable[[Path], str] | None = None,
) -> Iterator[tuple[int, dict[str, Any]]]:
    offsets: dict[str, int] = {}
    deadline = None if timeout is None else time.monotonic() + timeout
    position = 0
    finished = False
    while True:
        if flush:
            flush()
        try:
            segments = EventLog.journal_snapshot(root)
            for path, identity, (size, _) in segments:
                if offsets.get(identity) == size:
                    continue
                for event in appended_events(path, offsets, expected=identity, end=size):
                    position += 1
                    kind = event.get("type")
                    if kind in ("run_started", "run_resumed", "run_finished"):
                        finished = kind == "run_finished"
                    ts = event.get("ts")
                    if position > after and (since is None or not isinstance(ts, (float, int)) or ts > since):
                        yield position, event
            status = executor_status(root) if executor_status is not None else None
            if status in ("interrupted", "cancelled") or run_finish_is_current(finished, status):
                # Recheck the journal after observing the executor state to drain late writes.
                if segments == EventLog.journal_snapshot(root):
                    return
                continue
        except FileNotFoundError:
            # Retry in journal order rather than emitting from a replacement segment.
            pass
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("run event stream timed out")
        interval = float(os.environ.get("FORCHAT_SSE_POLL", "0.05"))
        wait(root, interval)


def follow_run_events(
    root: Path, *, since: float | None = None, timeout: float | None = None,
    flush: Callable[[], None] | None = None,
) -> Iterator[dict[str, Any]]:
    for _, event in _follow_records(root, since=since, timeout=timeout, flush=flush):
        yield event


def _resume_position(value: str) -> tuple[int, float | None]:
    if value.startswith("e"):
        index = value[1:]
        if index.isascii() and index.isdecimal() and len(index) < 16:
            return int(index), None
    try:
        timestamp = float(value)
    except ValueError:
        return 0, None
    return 0, timestamp if math.isfinite(timestamp) else None


def stream_run_events(handler: Any, root: Path | None, *, executor_status: Callable[[Path], str]) -> None:
    if root is None:
        handler._json(404, {"error": "run not found"})
        return
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
    handler.send_header("Cache-Control", "no-cache")
    handler.send_header("Connection", "close")
    handler.end_headers()

    value = handler.headers.get("Last-Event-ID") or parse_qs(urlsplit(handler.path).query).get("since", [""])[0]
    after, since = _resume_position(value)
    try:
        for position, event in _follow_records(root, after=after, since=since, executor_status=executor_status):
            ts = event.get("ts")
            # Explicit legacy timestamp clients keep their previous ID format.
            numeric = type(ts) is int or (type(ts) is float and math.isfinite(ts))
            event_id = ts if since is not None and numeric else f"e{position}"
            frame = f"id: {event_id}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
            handler.wfile.write(frame.encode("utf-8"))
            handler.wfile.flush()
        handler.wfile.write(b"data: [DONE]\n\n")
        handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        return
