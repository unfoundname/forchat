"""Project usage from the run journal; only numerical counters enter the index."""
from __future__ import annotations

import math
from datetime import datetime

from .pricing import BEIJING
from .primitives.usage_projection import (
    measured_usage,
    start_usage_delivery,
    usage_cursors,
)
from .run_activity import blank_activity, observe_activity
from .run_charges import charged, combine, receipt_entry


def empty_projection() -> dict:
    return {"start": None, "status": "interrupted", "finished": False, "elapsed": None, **usage_cursors(),
            "activity": blank_activity(), "templates": {}, "buckets": {}, "days": {}, "offsets": {}, "files": {}}


def _hourly(bucket):
    # Preserve the original /insights shape. A missing price never becomes zero.
    result = {k: bucket[k] for k in ("requests", "hit", "miss", "unknown", "output")}
    if not bucket.get("unpriced") and not bucket.get("missing") and set(bucket["costs"]) == {"CNY"}:
        result["costCny"] = bucket["costs"]["CNY"]
    return result


def project_event(state: dict, event: dict) -> None:
    ts = event.get("ts")
    if not isinstance(ts, (float, int)) or isinstance(ts, bool) or not math.isfinite(ts):
        return
    if state["start"] is None:
        state["start"] = ts
    kind = event.get("type")
    worker = event.get("worker_id")
    if kind == "worker_started" and isinstance(worker, str):
        if not start_usage_delivery(state, event):
            return
    entry = receipt_entry(event, measured_usage(state, event)) if kind == "worker_usage" and isinstance(worker, str) else None
    observe_activity(state["activity"], event, entry)
    if kind == "run_finished":
        state["finished"] = True
        state["status"] = str(event.get("status") or "done")
        elapsed = event.get("elapsed")
        state["elapsed"] = (elapsed if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool)
                            and math.isfinite(elapsed) and elapsed >= 0 else None)
    elif kind in ("run_resumed", "run_started", "worker_created", "worker_resumed",
                 "worker_followup_requested", "worker_followup_started", "worker_started"):
        state["finished"] = False
        state["elapsed"] = None
        state["status"] = "interrupted"  # live execution is observed separately from the journal
    if kind not in ("worker_usage", "tool_call", "worker_started"):
        return
    try:
        hour = datetime.fromtimestamp(ts, BEIJING).isoformat(timespec="hours")[:13]
    except (ValueError, OverflowError, OSError):
        return
    if kind == "worker_usage":
        if entry:
            model, counters = entry
            combine(state["buckets"].setdefault(hour, {}).setdefault(model, {}), counters)
    else:
        tools = state["days"].setdefault(hour[:10], {})
        name = event.get("tool")
        if kind == "tool_call" and isinstance(name, str) and name:
            tools[name] = tools.get(name, 0) + 1


def run_view(run_id: str, state: dict) -> dict:
    return {"id": run_id, "started_at": state["start"], "elapsed": state["elapsed"], "status": state["status"],
            "usage": charged(entry for w in state["activity"]["rows"].values() for entry in w["models"].values()),
            "buckets": [{"hour": hour, "model": model, **_hourly(bucket)}
                        for hour, models in sorted(state["buckets"].items()) for model, bucket in sorted(models.items())
                        if bucket.get("requests")],
            "toolDays": [{"date": day, "tools": tools} for day, tools in sorted(state["days"].items())] or None}
