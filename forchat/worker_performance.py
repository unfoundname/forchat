"""Evidence from completed assignments, keyed by the actual resolved template."""
from __future__ import annotations

import json
from collections import defaultdict
from statistics import fmean

from .project_task_workflow import definition_digest
from .run_activity import measured_time
from .run_charges import charged


def template_keys(definition):
    return {name: definition_digest([definition.get("name"), name, spec])
            for name, spec in definition.get("workers", {}).items() if isinstance(spec, dict)}


def read_template_keys(root):
    # Only hash frozen data. Loading a historical workflow could resolve new
    # catalog entries and make an older implementation look like today's one.
    package = root / "workflow.json"
    try:
        if (not package.is_file() or package.resolve() != package.absolute()
                or package.stat().st_size > 8_000_000):
            return {}
        return template_keys(json.loads(package.read_bytes()))
    except (ValueError, OSError, TypeError, AttributeError, RecursionError):
        return {}


def first_reviews(rows):
    """A failed review belongs to the named parent, never to every descendant."""
    reviews = {}
    for row in sorted(rows.values(), key=lambda item: item["born"]):
        target = row.get("parent")
        if (target not in rows or not row.get("reviewOf")
                or row["reviewOf"] != rows[target]["template"] or target in reviews):
            continue
        reviews[target] = {"worker": row["id"], "verdict": row["verdicts"].get("1")}
    return reviews


def _samples(states, keys):
    for run, state in states.items():
        if not state["finished"] or state["status"] not in ("done", "failed", "partial"):
            continue
        matches = {name for name, digest in state["templates"].items() if keys.get(name) == digest}
        if not matches:
            continue
        activity = state["activity"]
        rows = activity["rows"]
        reviews = first_reviews(rows)
        children_by_parent = defaultdict(list)
        for child in rows.values():
            if child.get("parent") and not child.get("reviewOf"):
                children_by_parent[child["parent"]].append(child)
        for wid, row in rows.items():
            if (row["template"] not in matches or row["started"] is None or row["ended"] is None
                    or row.get("outcome") not in ("done", "failed") or not row["inputReceipts"]):
                continue
            usage = charged(row["models"].values())
            times = measured_time(row, activity["last"])
            children = children_by_parent[wid]
            verdict = row["verdicts"].get(str(row["delivery"]))
            review = reviews.get(wid, {})
            if review and not rows[review["worker"]]["inputReceipts"]:
                review = {}
            yield {
                "run": run, "worker": wid, "template": row["template"], "category": row["category"],
                "reviewer": bool(row.get("reviewOf")), "firstReview": review.get("verdict"),
                "first": row["verdicts"].get("1"), "final": verdict,
                "passed": row["outcome"] == "done" and verdict == "PASS",
                "revisions": row["follows"], "repairs": row["repairs"],
                "elapsed": max(0, row["ended"] - row["started"]),
                "active": sum(v for k, v in times.items() if k not in ("queued", "paused", "operator")),
                "usage": usage, "model": next(iter(row["models"])) if len(row["models"]) == 1 else "多模型",
                "children": len(children), "peak": row["peakChildren"],
                "childPasses": sum(s["outcome"] == "done" and s["verdicts"].get(str(s["delivery"])) == "PASS"
                                   for s in children if s.get("outcome")),
                "waiting": times.get("waiting", 0), "ended": row["ended"],
            }


def _fraction(passed, total):
    return {"passed": passed, "total": total, "rate": passed / total if total else None}


def _mean(values):
    values = list(values)
    return round(fmean(values), 3) if values else None


def _summary(group):
    products = [row for row in group if not row["reviewer"]]
    reviews = [row["firstReview"] for row in products if row["firstReview"]]
    leads = [row for row in group if row["children"]]
    prices = defaultdict(list)
    for row in group:
        usage = row["usage"]
        if usage["complete"] and len(usage["costs"]) == 1:
            currency, cost = next(iter(usage["costs"].items()))
            prices[currency].append(cost)
    return {
        "samples": len(group), "runs": len({s["run"] for s in group}),
        "firstReview": _fraction(reviews.count("PASS"), len(reviews)),
        "firstPass": _fraction(sum(s["first"] == "PASS" for s in products), len(products)),
        "finalPass": _fraction(sum(s["passed"] for s in products), len(products)),
        "reviewsGiven": sum(s["reviewer"] for s in group),
        "reviewsReported": sum(s["reviewer"] and s["final"] is not None for s in group),
        "avgRepairs": _mean(s["repairs"] for s in products), "avgFollowups": _mean(s["revisions"] for s in group),
        "avgElapsed": _mean(s["elapsed"] for s in group), "avgActive": _mean(s["active"] for s in group),
        "avgCosts": [{"currency": k, "samples": len(v), "amount": fmean(v)} for k, v in sorted(prices.items())],
        "lead": {"samples": len(leads), "avgChildren": _mean(s["children"] for s in leads),
                 "avgPeak": _mean(s["peak"] for s in leads), "avgWait": _mean(s["waiting"] for s in leads),
                 "childPass": _fraction(sum(s["childPasses"] for s in leads), sum(s["children"] for s in leads))},
    }


def performance(states, definition, model=None):
    keys = template_keys(definition.to_dict())
    grouped = defaultdict(list)
    for sample in _samples(states, keys):
        if not model or sample["model"] == model:
            grouped[sample["template"]].append(sample)
    result = {}
    for name, group in grouped.items():
        def groups(key):
            values = defaultdict(list)
            for row in group:
                values[row[key]].append(row)
            return [{"key": value, **_summary(rows)} for value, rows in sorted(values.items())]

        result[name] = {
            **_summary(group), "groups": groups("category"), "models": groups("model"),
            "recent": sorted(group, key=lambda row: row["ended"], reverse=True)[:8],
        }
    return result


def dispatch_notes(profiles):
    """Numeric guidance only. Never send prior task text, paths, titles or raw events to the model."""
    result = {}
    for name, data in profiles.items():
        parts = [f"样本{data['samples']}"]
        for key, label in (("firstReview", "首次独验通过"), ("firstPass", "首轮交付通过")):
            count = data[key]
            if count["total"]:
                parts.append(f"{label}{count['passed']}/{count['total']}")
        if data["lead"]["samples"]:
            parts.append(f"协调{data['lead']['samples']}次，平均直属并发峰值{data['lead']['avgPeak']:.1f}")
        if data["avgRepairs"] is not None:
            parts.append(f"平均返修{data['avgRepairs']:.1f}次")
        parts.append(f"平均耗时{data['avgElapsed']:.0f}秒")
        for cost in data["avgCosts"][:2]:
            parts.append(f"{cost['samples']}份均价{cost['amount']:.3f}{cost['currency']}")
        result[name] = "，".join(parts)
    return result


def claim_profiles(profiles):
    """Keep only observed product outcomes, split by the original acceptance scope."""
    result = {}
    for name, profile in profiles.items():
        groups = {}
        for row in profile["groups"]:
            total = row["finalPass"]["total"]
            if not total or row["key"] not in ("single", "multiple", "visual"):
                continue
            groups[row["key"]] = {
                "samples": total,
                "runs": row["runs"],
                "first_passed": row["firstPass"]["passed"],
                "final_passed": row["finalPass"]["passed"],
                "reviewed": row["firstReview"]["total"],
                "review_passed": row["firstReview"]["passed"],
                "repairs": row["avgRepairs"],
            }
        if groups:
            result[name] = groups
    return result
