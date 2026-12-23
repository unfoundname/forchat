"""Recover elapsed time when viewing older discussion replies."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path

from .primitives.store import EventLog


_INTERACTION = re.compile(r"interaction-[0-9a-f]{32}")
_MAX_ESTIMATED_WAIT_SECONDS = 150


def _positive_or_zero(value: object) -> bool:
    return type(value) in (float, int) and 0 <= value < float("inf")


def _event_identity(event: dict) -> tuple | None:
    kind, stamp = event.get("type"), event.get("ts")
    worker, tool = event.get("worker_id"), event.get("tool")
    if isinstance(kind, str) and _positive_or_zero(stamp) and isinstance(worker, str):
        return kind, stamp, worker, tool if isinstance(tool, str) else None
    return None


def _finished_interactions(root: Path, windows: dict):
    if not root.is_dir() or root.is_symlink():
        return
    for path in root.iterdir():
        if not _INTERACTION.fullmatch(path.name) or not path.is_dir() or path.is_symlink():
            continue
        first_time = None
        nearby = []
        identities = set()
        answer = latest_text = ""
        for event in EventLog.iter_existing(path):
            if not isinstance(event, dict) or not _positive_or_zero(event.get("ts")):
                continue
            stamp = event["ts"]
            if first_time is None:
                first_time = stamp
                nearby = [key for key, (start, end) in windows.items() if start <= stamp <= end]
                if not nearby:
                    break
            kind = event.get("type")
            if kind == "run_finished":
                elapsed = event.get("elapsed")
                if first_time <= stamp and _positive_or_zero(elapsed):
                    yield path, elapsed, stamp, nearby, identities, (answer or latest_text).strip()
                break
            if identity := _event_identity(event):
                identities.add(identity)
            if kind == "assistant_message" and isinstance(event.get("text"), str):
                latest_text = event["text"]
            if kind == "report":
                report = event.get("report")
                if isinstance(report, dict) and report.get("verdict") == "PASS" and isinstance(report.get("summary"), str):
                    answer = report["summary"]


def restore_reply_times(root: Path, messages: list[dict]) -> None:
    """Fill missing timing on an isolated view without mutating stored messages."""
    candidates: dict[str, dict] = {}
    users: dict[str, float] = {}
    estimates: dict[str, float] = {}
    windows: dict[str, tuple[float, float]] = {}
    previous = None
    for message in messages:
        stamp = message.get("created_at")
        if message.get("role") == "user" and _positive_or_zero(stamp):
            users[message["id"]] = stamp
        if (message.get("role") == "assistant" and not _positive_or_zero(message.get("elapsed_seconds"))
                and _positive_or_zero(stamp)):
            identifier = message["id"]
            candidates[identifier] = message
            source = message.get("reply_to")
            if source in users and users[source] <= stamp:
                windows[identifier] = (users[source], stamp)
            if previous and previous.get("role") == "user" and source in (None, previous.get("id")):
                start = previous.get("created_at")
                if _positive_or_zero(start) and 0 < stamp - start <= _MAX_ESTIMATED_WAIT_SECONDS:
                    estimates[identifier] = stamp - start
        previous = message
    fingerprints = {
        key: {identity for event in (message.get("events") or []) if isinstance(event, dict)
              and (identity := _event_identity(event))}
        for key, message in candidates.items()
    }
    matches = defaultdict(list)
    uses = Counter()
    if windows:
        for path, elapsed, finish, nearby, identities, answer in _finished_interactions(root, windows):
            for key in nearby:
                if finish > windows[key][1]:
                    continue
                expected = fingerprints[key]
                if (expected.issubset(identities) if expected else answer == candidates[key].get("text")):
                    matches[key].append((path, elapsed))
                    uses[path] += 1
    for key, message in candidates.items():
        found = matches[key]
        if len(found) == 1 and uses[found[0][0]] == 1:
            message["elapsed_seconds"] = found[0][1]
        elif key in estimates:
            message["elapsed_seconds"] = estimates[key]
            message["elapsed_estimated"] = True
