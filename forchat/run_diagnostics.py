"""Public, evidence-based run and Worker diagnostics built from the journal index."""
from __future__ import annotations

from collections import Counter, defaultdict

from .run_activity import active_call, measured_time, single_waits
from .run_charges import breakdown, charged
from .run_operations import execution_ratio, request_summary
from .runs import ACTIVE_EXECUTOR_STATUSES
from .worker_performance import first_reviews


def _execution(items):
    outcomes: Counter[str] = Counter()
    actions: Counter[str] = Counter()
    duration = 0.0
    refused = 0
    for item in items:
        outcomes.update(item["execution"])
        actions.update(item["actions"])
        duration += item["seconds"]
        refused += item.get("preflightRejected", 0)
    return {"execution": dict(outcomes), "actions": dict(actions), "seconds": round(duration, 3),
            "paired": outcomes.total(), "successRate": execution_ratio(outcomes),
            **request_summary(outcomes, refused)}


def _tools(rows):
    grouped = defaultdict(list)
    for row in rows:
        for name, data in row["tools"].items():
            grouped[name].append(data)
    results = [{"name": name, **_execution(items)} for name, items in grouped.items()]
    return {**_execution(results), "unpaired": sum(row["unpaired"] for row in rows),
            "byTool": sorted(results, key=lambda t: -t["paired"])}


def _worker(row, end, active, review):
    times = measured_time(row, end)
    elapsed = sum(times.values())
    call = active_call(row) if active else None
    running = active and row["active"]
    phase = row["phase"] if active else "inactive"
    blocked: list[str] = call.get("pending", []) if call and phase == "waiting" else []
    only = blocked[0] if len(blocked) == 1 else None
    return {
        **{k: row[k] for k in ("id", "parent", "template", "delivery", "verdicts", "started", "ended",
                              "follows", "repairs", "repairSources", "peakChildren", "compactions", "category", "issues")},
        "review": review, "times": times, "accounted": round(elapsed, 3),
        "phase": phase, "running": running, "currentTool": call and call["tool"],
        "currentTarget": only, "last": row["last"],
        "singleSeconds": max(0.0, end - max(row["clock"], call["targetSince"])) if only and call else None,
        "phaseSeconds": max(0.0, end - row["clock"]) if phase != "inactive" else None,
        "sinceEvent": max(0.0, end - row["last"]) if running else None,
        "mergeChecks": [dict(e) for e in row.get("mergeChecks",())],
        "waits": single_waits(row, end), "packages": [dict(op) for op in row["packages"]],
        "tools": _tools([row]), "result": row.get("outcome"), **breakdown(row),
    }


def _findings(workers, active, capacity):
    """Diagnose an observation, without declaring that elapsed time was wasted."""
    findings = []
    busy = [w for w in workers if w["running"] and w["phase"] not in ("operator", "paused", "waiting")]
    if (active and capacity and capacity["available"] > 0 and len(busy) == 1 and capacity["running"] == 1
            and capacity["pending"] == 0 and busy[0]["category"] != "review"):
        solo = busy[0]
        for owner in workers:
            if (owner["currentTarget"] == solo["id"] and owner["phase"] == "waiting"
                    and solo["parent"] == owner["id"]
                    and owner["singleSeconds"] >= 120):
                findings.append({"worker": solo["id"], "kind": "solo", "priority": 0,
                                 "target": owner["id"], "seconds": owner["singleSeconds"],
                                 "available": capacity["available"]})
    for row in workers:
        key = row["id"]

        def note(kind, priority, **detail):
            findings.append({"worker": key, "kind": kind, "priority": priority, **detail})

        phase, age = row["phase"], row["phaseSeconds"]
        if active and phase not in ("inactive", "paused", "operator"):
            if phase == "queued" and age >= 60:
                note("queue", 1, seconds=age)
            elif phase == "waiting" and age >= 120:
                if not any(n["kind"] == "solo" and n["target"] == key for n in findings):
                    note("waiting", 0, target=row["currentTarget"],
                         seconds=row["singleSeconds"] if row["currentTarget"] else age)
            elif row["sinceEvent"] is not None and row["sinceEvent"] >= 300:
                note("quiet", 0, seconds=row["sinceEvent"], tool=row["currentTool"])
            elif row["currentTool"] and age >= 120:
                note("longTool", 1, tool=row["currentTool"], seconds=age)
        for entry in row["waits"]:
            if (entry["seconds"] >= 300 and not (entry.get("liveSeconds") and phase == "waiting" and age >= 120)):
                note("singleWait", 2, target=entry["target"], count=entry["calls"], seconds=entry["seconds"])
        if len(row["packages"]) >= 2:
            note("packages", 2, count=len(row["packages"]), seconds=sum(p["seconds"] for p in row["packages"]))
        if row["follows"] >= 2:
            note("followups", 3, count=row["follows"], repairs=row["repairs"])
        for tool in row["tools"]["byTool"]:
            if tool["execution"].get("failed", 0) >= 3:
                note("toolFaults", 3, tool=tool["name"], count=tool["execution"]["failed"])
    return sorted(findings, key=lambda n: (n["priority"], -n.get("seconds", 0), -n.get("count", 0)))


def diagnose(run_id, state, status, now, *, capacity=None):
    activity = state["activity"]
    active = status in ACTIVE_EXECUTOR_STATUSES
    end = max(activity["last"], now) if active else activity["last"]
    rows = activity["rows"]
    reviews = first_reviews(rows)
    workers = [_worker(row, end, active, reviews.get(wid)) for wid, row in rows.items()]
    start = state["start"]
    elapsed = state.get("elapsed") if not active else None
    if elapsed is None and activity["clockStart"] is not None:
        elapsed = max(0.0, end - activity["clockStart"])
    completed = [w for w in workers if w["parent"] and w["result"] in ("done", "failed")]
    packages = [p for w in workers for p in w["packages"]]
    return {
        "id": run_id, "status": status, "active": active, "started": start, "observedAt": end, "elapsed": elapsed,
        "firstDispatch": activity["firstDispatch"],
        "limit": activity["limit"], "peak": activity["peak"], "running": sum(w["running"] for w in workers),
        "queued": sum(w["phase"] == "queued" for w in workers), "workers": workers,
        "completed": len(completed), "firstPass": sum(w["verdicts"].get("1") == "PASS" for w in completed),
        "finalPass": sum(w["result"] == "done" and w["verdicts"].get(str(w["delivery"])) == "PASS"
                         for w in completed),
        "usage": charged(w["usage"] for w in workers), "tools": _tools(rows.values()),
        "packageCount": len(packages), "packageSeconds": sum(item["seconds"] for item in packages),
        "capacity": capacity, "findings": _findings(workers, active and status != "paused", capacity),
    }
