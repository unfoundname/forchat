"""Read a single worker's event history from a run directory."""
from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from math import inf, isfinite
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .primitives.store import EventLog
from .primitives.worker_events import model_interruption, project_worker_events
from .run_worker_trace import worker_trace_index


def summary_signature(run_dir: Path) -> tuple[int, int]:
    total, latest = 0, 0
    for path in [*run_dir.glob("events*.jsonl"), run_dir / "tools.jsonl"]:
        try:
            stat = path.stat()
        except OSError:
            continue
        total += stat.st_size
        latest = max(latest, stat.st_mtime_ns)
    return latest, total


def recorded_run_status(summary: dict) -> str:
    status = summary.get("status", "unknown")
    # A run restored from its journal can look running after the launcher has exited.
    return "interrupted" if status == "running" and summary.get("alive") is False else status


TIMEOUT_DETAIL = "主控达到运行时限，本轮未签发。"


def root_delivery_outcome(view) -> dict:
    """Presentation metadata for the completed phase; scheduler status stays intact."""
    if not view.finished or view.finished.get("status") != "failed":
        return {}
    root = view.current_root()
    if not root or root["done_order"] < view.phase_start or not root["done"]:
        return {}
    done = root["done"]
    interrupted = model_interruption(root, view)
    if interrupted == "network_interrupted":
        return {"outcome": interrupted, "outcomeDetail": "模型连接中断，保留原进度。",
                "networkCheckpoint": view.finished["ts"]}
    if interrupted == "balance_required":
        return {"outcome":"balance_required","outcomeDetail":"模型服务余额不足，任务已中断。",
                "balanceCheckpoint":view.finished["ts"]}
    reason = done.get("reason")
    if reason == "wall_clock":
        return {"outcome": "wall_clock", "outcomeDetail": TIMEOUT_DETAIL}
    report = view.latest_report(root_only=True) or {}
    unresolved = report.get("unresolved") or []
    # Historical fallback reports record the reason as their final unresolved item.
    reported = done.get("reported", bool(report) and f"worker 结束原因：{reason}" not in unresolved)
    if reported and reason == "stop" and report.get("verdict") in ("FAIL", "PARTIAL"):
        state = "partial" if report["verdict"] == "PARTIAL" else "rejected"
    elif reason == "stop" and not reported:
        state = "missing_report"
    elif reason:
        state = reason
    else:
        return {}
    return {"outcome": state, **({"outcomeDetail": unresolved[0]} if unresolved and reported else {})}


def _worker_events(run_dir: Path, worker_id: str, at: float | None) -> Iterator[dict[str, Any]]:
    for event in EventLog.iter_existing(run_dir):
        if not isinstance(event, dict) or event.get("worker_id") != worker_id:
            continue
        timestamp = event.get("ts")
        if at is None or isinstance(timestamp, (float, int)) and not isinstance(timestamp, bool) and -inf < timestamp <= at:
            yield event


def worker_history(
    run_dir: Path, worker_id: str, limit: int = 200, *, event_types: set[str] | None = None, at: float | None = None,
) -> list[dict[str, Any]]:
    limit = max(1, min(limit, 1000))
    recent: deque[dict[str, Any]] = deque(maxlen=limit)
    delivery = 1
    requirements = None
    for event in _worker_events(run_dir, worker_id, at):
        event_delivery = event.get("delivery")
        if type(event_delivery) is int and event_delivery > delivery:
            delivery = event_delivery
            requirements = None
        kind = event.get("type")
        if event_types is not None and (not isinstance(kind, str) or kind not in event_types):
            continue
        if event.get("delivery", 1) == delivery and event.get("required_outputs"):
            requirements = event
        recent.append(event)
    if limit > 1 and len(recent) == limit and requirements is not None and requirements not in recent:
        recent.popleft()
        recent.appendleft(requirements)
    return list(recent)


def worker_history_response(handler: Any, runs_root: Path, run_id: str, worker_id: str) -> None:
    run_dir = runs_root / run_id
    if not run_dir.is_dir():
        handler._json(404, {"error": "run not found"})
        return
    try:
        query = parse_qs(urlsplit(handler.path).query, keep_blank_values=True, max_num_fields=16)
    except ValueError:
        handler._json(400, {"error": "invalid worker history filter"})
        return
    task = query.get("view") == ["task"]
    timestamps = query.get("at", [])
    try:
        at = float(timestamps[0]) if timestamps else None
        if len(timestamps) > 1 or at is not None and not isfinite(at):
            raise ValueError
    except ValueError:
        handler._json(400, {"error": "invalid task timestamp" if task else "invalid history timestamp"})
        return
    if query.get("view") == ["trace"]:
        indices = query.get("index", [])
        if indices and (len(indices) != 1 or not indices[0].isascii() or not indices[0].isdecimal() or len(indices[0]) > 15):
            handler._json(400, {"error": "invalid trace index"})
            return
        result = worker_trace_index(run_dir, worker_id).response(run_dir, worker_id, int(indices[0]) if indices else None, at)
        if result is not None and not indices and query.get("issues") == ["1"]:
            events = result["events"]
            issues = []
            by_index = {row["traceIndex"]: row for row in events}
            for row in events:
                if (row.get("type") not in ("tool_result", "tool_rejected")
                        or (row.get("tool_execution") not in ("failed", "invalid", "denied")
                            and row.get("action_result") not in ("command_failed", "check_failed")
                            and row.get("reason") != "not_in_whitelist")):
                    continue
                index = row.get("callTraceIndex")
                call = by_index.get(index, {})
                issues.append({**row, "arguments": call.get("arguments")})
            result = {"events": issues}
        handler._json(200 if result is not None else 404, result if result is not None else {"error": "trace row not found"})
        return
    if task:
        row = project_worker_events(_worker_events(run_dir, worker_id, at)).workers.get(worker_id)
        if not row or row["created"] is None:
            handler._json(404, {"error": "worker not found at this time"})
            return
        handler._json(200, {"task": row["task"], "delivery": row["delivery"]})
        return
    selection = query.get("types", [""])[0]
    event_types = set(selection.split(",")) if selection else None
    limit = 1000 if event_types is not None else 200
    handler._json(200, {"events": worker_history(run_dir, worker_id, limit, event_types=event_types, at=at)})
