"""Incremental event-time accounting for the run index. No prompts, commands or outputs."""
from __future__ import annotations

from math import isfinite

from .run_charges import charge
from .run_operations import record_operation
from .workflows.claim_fit import acceptance_category

_FINISHED = {"worker_done", "worker_hard_killed", "worker_force_stopped", "worker_killed_on_shutdown"}
_EVENTS = _FINISHED | {
    "worker_created", "task_claimed", "worker_queued", "worker_started", "worker_followup_requested", "worker_resumed",
    "worker_followup_started", "worker_restarted", "worker_followup_cancelled", "worker_status_updated",
    "worker_terminal_taken", "worker_terminal_returned", "worker_usage", "worker_error", "worker_retry",
    "round_start", "round_finish", "context_compacted", "report", "tool_call", "tool_result", "tool_rejected",
    "checks_result", "checks_invalidated", "thinking", "assistant_message", "worker_message",
    "worker_artifact_written", "worker_context", "command_observations", "slice_merged",
}


def blank_activity():
    return {"schema": 6, "clockStart": None, "last": 0, "rows": {}, "peak": 0, "paused": False, "firstDispatch": None, "limit": None}


def _blank(wid, at):
    return {"id": wid, "born": at, "last": at, "parent": None, "template": None, "delivery": 1, "inputReceipts": 0,
            "runs": 0, "started": None, "ended": None, "clock": at, "phase": "inactive", "active": False,
            "time": {}, "verdicts": {}, "models": {}, "charges": {}, "open": {}, "tools": {}, "issues": [],
            "packages": [], "waits": {}, "unpaired": 0, "peakChildren": 0, "category": "unspecified",
            "repairs": 0, "repairSources": {}, "follows": 0, "compactions": 0}


def _advance(row, at, phase):
    current = row["phase"]
    if phase == current:
        return
    start = row["clock"]
    if current != "inactive":
        seconds = max(0, at - start)
        times = row["time"]
        times[current] = times.get(current, 0.0) + seconds
    row.update(clock=max(start, at), phase=phase)


def _finish(row, at):
    _advance(row, at, "inactive")
    row["active"] = False
    row["unpaired"] += sum(len(v) for v in row["open"].values())
    row["open"].clear()
    for key in ("operator", "round", "compacted", "queued"):
        row.pop(key, None)


def active_call(row):
    return next((calls[-1] for calls in reversed(list(row["open"].values()))
                 if calls and calls[-1] and not calls[-1].get("background") and calls[-1]["delivery"] == row["delivery"]), None)


def _phase(row, paused):
    if not row["active"]:
        return "queued" if row.get("queued") else "inactive"
    if row.get("operator"):
        return "operator"
    if paused:
        return "paused"
    if call := active_call(row):
        return call["activity"]
    return "model" if row.get("round") is not None else "other"


def _watch_children(activity, row, at):
    call = active_call(row)
    if not call or call["activity"] != "waiting":
        return
    children = activity["rows"]
    targets = call.pop("targets", None) or [key for key, child in children.items() if child["parent"] == row["id"]]
    pending = [key for key in targets if key in children and children[key]["ended"] is None]
    call["pending"] = pending
    call["targetSince"] = at
    if call["merging"] and not pending:
        call["activity"] = "tools"


def _returned(activity, row, at):
    parent = activity["rows"].get(row["parent"])
    call = active_call(parent) if parent else None
    if not call or row["id"] not in call.get("pending", ()):
        return
    call["pending"].remove(row["id"])
    call["targetSince"] = at
    if call["any"]:
        call["pending"].clear()
    # A wait-and-merge operation keeps running after the final child result.
    if call["merging"] and not call["pending"]:
        call["activity"] = "tools"
        _advance(parent, at, _phase(parent, activity["paused"]))


def _describe_scope(row, pre):
    cases = pre.get("acceptance_cases") or []
    if isinstance(pre.get("review_parent"), dict):
        row["reviewOf"] = pre["review_parent"].get("template")
        row["category"] = "review"
    elif cases:
        row["category"] = acceptance_category(cases)


def _describe(row, event, activity):
    pre = event.get("dispatch_preflight") or {}
    parent = event.get("parent")
    row.update(parent=parent, template=event.get("template"), born=event["ts"])
    if parent and activity["firstDispatch"] is None:
        activity["firstDispatch"] = max(0.0, event["ts"] - activity["clockStart"])
    _describe_scope(row, pre)
    if old := pre.get("replaces"):
        for other in pre.get("adopted", ()):
            child = activity["rows"].get(other)
            if child and child["parent"] == old:
                child["parent"] = row["id"]


def _start(row, at, activity):
    row.update(active=True, queued=False, started=row["started"] if row["started"] is not None else at,
               ended=None, runs=row["runs"] + 1, outcome=None)
    rows = activity["rows"]
    running = [v for v in rows.values() if v["active"]]
    activity["peak"] = max(activity["peak"], len(running))
    if parent := rows.get(row["parent"]):
        count = sum(1 for other in running if other["parent"] == parent["id"] and not other.get("reviewOf"))
        parent["peakChildren"] = max(parent["peakChildren"], count)


def observe_activity(activity, event, entry=None):
    at, kind = event["ts"], event.get("type")
    if activity["clockStart"] is None:
        activity["clockStart"] = at
    if kind == "run_resumed":
        # The journal keeps real timestamps for chronology and billing. Only the
        # execution clock skips the interval between phases.
        carried = event.get("elapsed_before")
        if type(carried) in (float, int) and 0 <= carried <= 1e12 and isfinite(carried):
            activity["clockStart"] = at - carried
    if kind in ("run_started", "run_resumed", "run_finished"):
        stop = at if kind == "run_finished" else activity["last"]
        for row in activity["rows"].values():
            _finish(row, stop)
        activity["paused"] = False
    activity["last"] = max(at, activity["last"])
    if kind in ("pause_requested", "resume_requested"):
        activity["paused"] = kind == "pause_requested"
        for row in activity["rows"].values():
            _advance(row, at, _phase(row, activity["paused"]))
    if kind=="merge_check_result":
        target=activity["rows"].get(event.get("owner"))
        if target:
            recent=target.setdefault("mergeChecks",[])
            recent.append({"at":at, "delivery":event.get("owner_delivery",target["delivery"]),
                           "name":str(event.get("check",""))[:94],"status":str(event.get("status","unknown")),
                           "commit":str(event.get("commit",""))[:12]})
            del recent[:-32]
        return
    if kind == "slice_repair_routed" and isinstance(event.get("owner"), str) and event["owner"] in activity["rows"]:
        activity["rows"][event["owner"]]["routedRepair"] = True
    wid = event.get("worker_id")
    if not isinstance(wid, str) or not wid or kind not in _EVENTS:
        return
    rows = activity["rows"]
    if wid not in rows:
        rows[wid] = _blank(wid, at)
    row = rows[wid]
    number = event.get("delivery", row["delivery"])
    if type(number) is not int or number < 1:
        return
    if kind == "worker_usage" and entry:
        charge(row, event, entry)
        if event.get("receipt") and sum(entry[1].get(k, 0) for k in ("hit", "miss", "unknown")):
            row["inputReceipts"] += 1
    if number < row["delivery"]:
        return
    if number > row["delivery"]:
        _finish(row, at)
        row.update(delivery=number, ended=None, outcome=None)
    row["last"] = max(at, row["last"])
    if kind == "worker_created":
        _describe(row, event, activity)
    elif kind == "task_claimed":
        _describe_scope(row, event.get("binding") or {})
    elif kind == "worker_queued":
        row["queued"] = True
        limit = event.get("max_concurrent")
        if type(limit) is int and limit > 0:
            activity["limit"] = limit
    elif kind == "worker_followup_requested":
        if number > row.get("lastFollowup", 1):
            assigned = row.pop("routedRepair", False)
            prior = row["verdicts"].get(str(number - 1))
            owner = rows.get(row.get("parent")) or {}
            same = owner and event.get("sender") == owner["id"] and not row.get("reviewOf")
            failed_review = owner.get("failedReview")
            # A follow-up must reference the actual failed independent review or explicitly
            # return failed checks for correction. A mere second delivery is not a repair.
            note = str(event.get("message") or "")[:320]
            review_fix = failed_review and failed_review in note and ("独验" in note or "复核" in note)
            check_fix = owner.get("failedChecks") and "run_checks" in note and ("修正" in note or "返修" in note)
            early = same and event.get("trigger")=="merge"
            if not row.get("reviewOf") and (early or assigned or prior in ("FAIL", "PARTIAL") or same and (review_fix or check_fix)):
                row["repairs"] += 1
                cause = "merge" if early else "routed" if assigned else "report" if prior in ("FAIL", "PARTIAL") else (
                    "review" if review_fix else "checks")
                row["repairSources"][str(number)] = cause
            row["follows"] += 1
            row["lastFollowup"] = number
    elif kind == "worker_started":
        _start(row, at, activity)
    elif kind in _FINISHED or kind in ("worker_followup_cancelled", "worker_restarted"):
        _finish(row, at)
        row.update(ended=at, outcome=event.get("status", "stopped"))
        if kind != "worker_restarted":
            _returned(activity, row, at)
    elif kind == "round_start":
        row["round"] = event.get("round", 0)
    elif kind == "round_finish" and event.get("round") == row.get("round"):
        row.pop("round", None)
    elif kind == "context_compacted":
        row["compacted"] = True
        row["compactions"] += 1
    elif kind in ("worker_terminal_taken", "worker_terminal_returned"):
        row["operator"] = kind == "worker_terminal_taken"
    elif kind == "checks_result":
        row["failedChecks"] = event.get("passed") is False
    elif kind == "checks_invalidated":
        row.pop("failedChecks", None)
    elif kind == "report":
        value = (event.get("report") or {}).get("verdict")
        if value in ("PASS", "PARTIAL", "FAIL"):
            row["verdicts"][str(number)] = value
            if row.get("reviewOf") and row["parent"] in rows:
                owner = rows[row["parent"]]
                if owner["template"] == row["reviewOf"]:
                    owner["failedReview"] = wid if value != "PASS" else None
    elif kind in ("tool_call", "tool_result", "tool_rejected"):
        record_operation(row, event)
        if kind == "tool_call":
            _watch_children(activity, row, at)
    _advance(row, at, _phase(row, activity["paused"]))


def measured_time(row, end):
    times = row["time"].copy()
    if row["phase"] != "inactive":
        phase = row["phase"]
        times[phase] = times.get(phase, 0) + max(0, end - row["clock"])
    return {k: round(v, 3) for k, v in times.items()}


def single_waits(row, end):
    waits = {key: dict(value) for key, value in row["waits"].items()}
    call = active_call(row)
    if call and call.get("target"):
        target = call["target"]
        value = waits.setdefault(target, {"calls": 0, "seconds": 0.0, "longest": 0.0})
        seconds = max(0, end - call["ts"])
        value.update(liveSeconds=seconds, seconds=value["seconds"] + seconds, calls=value["calls"] + 1,
                     longest=max(seconds, value["longest"]))
    return [{"target": key, **value} for key, value in waits.items()]
