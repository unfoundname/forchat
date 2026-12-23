"""Reconcile per-delivery model receipts without pricing estimates or currency conversions."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from .pricing import BEIJING
from .primitives.usage_projection import add_measured_usage, measured_price

_COUNTERS = ("requests", "hit", "miss", "unknown", "output", "unpriced", "missing")


def combine(total: dict, counters: dict) -> None:
    add_measured_usage(total, {k: counters[k] for k in _COUNTERS if k in counters})
    costs = total.setdefault("costs", {})
    for currency, amount in counters.get("costs", {}).items():
        costs[currency] = costs.get(currency, 0.0) + amount


def model_label(provider, name):
    """Keep the original default-provider labels and separate every other route."""
    model = name[:160] if isinstance(name, str) and name else "未记录模型"
    return f"{provider}:{model}" if provider and provider != "deepseek" else model


def receipt_entry(event: dict, measured: tuple | None):
    if measured is None:
        if event.get("receipt", ...) is not None:
            return None
        counters: dict = {"missing": 1}
    else:
        values, receipt = measured
        price = measured_price(receipt)
        counters = {**values, "costs": dict([price]) if price else {}, "unpriced": int(not price)}
    return model_label(event.get("provider_id"), event.get("model")), counters


def charge(row: dict, event: dict, entry: tuple) -> None:
    number = event.get("delivery", row["delivery"])
    if type(number) is not int or number < 1:
        return
    phases = row["charges"].setdefault(str(number), {})
    if event.get("purpose") == "compaction":
        phase = "summary"
    elif not phases or phases.keys() <= {"summary"}:
        phase = "followup" if number > 1 else "first"
    elif row.pop("compacted", False):
        phase = "afterCompact"
    else:
        phase = "continued"
    model, counters = entry
    combine(phases.setdefault(phase, {}), counters)
    combine(row["models"].setdefault(model, {}), counters)


def charge_view(totals: dict) -> dict:
    row = {k: totals.get(k, 0) for k in _COUNTERS}
    known = row["hit"] + row["miss"]
    inputs = known + row["unknown"]
    return {
        **row, "input": inputs, "tokens": inputs + row["output"], "costs": dict(totals.get("costs", {})),
        "hitRate": row["hit"] / known if known else None,
        "complete": bool(row["requests"] and not row["unpriced"] and not row["missing"]),
    }


def charged(rows) -> dict:
    total: dict = {}
    for row in rows:
        combine(total, row)
    return charge_view(total)


def breakdown(row: dict) -> dict:
    return {
        "usage": charged(row["models"].values()),
        "models": [{"model": key, **charge_view(usage)} for key, usage in row["models"].items()],
        "deliveries": [
            {"number": int(number), "usage": charged(phases.values()),
             "phases": [{"name": k, **charge_view(v)} for k, v in phases.items()]}
            for number, phases in sorted(row["charges"].items(), key=lambda pair: int(pair[0]))
        ],
    }


def expense_ledger(snapshot, period, project=None, *, today=None):
    """Charge by receipt date, even for an overnight or resumed run."""
    today = today or datetime.now(BEIJING).date()
    span = {"today": 1, "week": 7, "month": 30, "all": None}[period]
    start = (today - timedelta(days=span - 1)).isoformat() if span else None
    models: dict[str, dict] = defaultdict(dict)
    projects: dict[str | None, dict] = defaultdict(dict)
    dates: dict[str, dict] = defaultdict(dict)
    hours: dict[str, dict] = defaultdict(dict)
    names = {}
    runs = []
    for row in snapshot["runs"]:
        pid = row["project_id"]
        if project is not None and project != pid:
            continue
        names[pid] = row["project_name"]
        usage: dict = {}
        for hour, buckets in row["hours"].items():
            day = hour[:10]
            if start and not start <= day <= today.isoformat():
                continue
            for model, bucket in buckets.items():
                combine(models[model], bucket)
                combine(projects[pid], bucket)
                combine(dates[day], bucket)
                combine(hours[hour], bucket)
                combine(usage, bucket)
        if usage or not span and project is not None:
            runs.append({**{k: row[k] for k in ("id", "started_at", "status", "name")},
                         "project": pid, "usage": charge_view(usage)})
    return {"period": period, "project": project, "runs": runs, "usage": charged(models.values()),
            "models": [{"name": key, "usage": charge_view(value)} for key, value in models.items()],
            "projects": [{"id": pid, "name": names[pid], "usage": charge_view(value)}
                         for pid, value in projects.items()],
            "days": [{"date": day, "usage": charge_view(dates[day])} for day in sorted(dates, reverse=True)],
            "hours": [{"hour": hour, "usage": charge_view(hours[hour])} for hour in sorted(hours)],
            "indexing": snapshot["indexing"], "errors": snapshot["errors"]}
