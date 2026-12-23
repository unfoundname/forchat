"""Workflow hints from comparable completed assignments. Never grants ownership."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import isfinite


def acceptance_category(cases):
    if any(isinstance(c, dict) and c.get("required_image") for c in cases):
        return "visual"
    if not cases:
        return "unspecified"
    return "single" if len(cases) == 1 else "multiple"


def slot_model(runtime, slot):
    routes = getattr(runtime, "worker_models", None)
    if routes:
        return routes.select(slot["template"], slot.get("model")).key
    return getattr(runtime, "model", None)


def _adjustment(stats):
    """Shrink small or single-run samples towards zero. No inference from missing review."""
    total = stats["samples"]
    runs = stats["runs"]
    first, final = stats["first_passed"], stats["final_passed"]
    reviewed, passed = stats["reviewed"], stats["review_passed"]
    repairs = stats["repairs"]
    if not (
        all(type(value) is int for value in (total, runs, first, final, reviewed, passed))
        and 1 <= runs <= total
        and 0 <= first <= total
        and 0 <= final <= total
        and 0 <= passed <= reviewed <= total
        and type(repairs) in (float, int)
        and isfinite(repairs)
        and repairs >= 0
    ):
        raise ValueError("invalid assignment history")
    if total < 2:
        return 0.0
    effective = min(total, runs * 2)
    delivery = 0.75 * (2 * first / total - 1) + 1.25 * (2 * final / total - 1)
    delivery -= min(1, repairs / 2)
    review = 1.5 * (2 * passed - reviewed) / (reviewed + 3)
    raw = delivery * effective / (effective + 3) + review
    return round(max(-2.5, min(2.5, raw)), 3)


@dataclass(frozen=True)
class ClaimFit:
    template: str
    model: str
    history: dict

    def matches(self, worker):
        return self.template == worker.template and (
            not self.model or (worker.dispatch_preflight or {}).get("model_choice") == self.model
        )


def comparable_history(runtime, card, slots):
    """Score only offered routes for this category. Keep different models separate."""
    profiles = getattr(runtime, "claim_history", {})
    if not profiles:
        return {}, {}, {}
    category = acceptance_category(card["acceptance_cases"])
    grades: defaultdict[str, dict[str, float]] = defaultdict(dict)
    evidence = []
    for slot in slots:
        name, model = slot["template"], slot_model(runtime, slot)
        if model in grades[name]:
            continue
        grades[name][model] = 0.0
        try:
            stats = profiles[model][name][category]
            delta = _adjustment(stats)
        except (KeyError, TypeError, ArithmeticError, ValueError):
            continue
        grades[name][model] = delta
        evidence.append(
            {
                "template": name,
                "model": model,
                "adjustment": delta,
                **{
                    k: stats[k]
                    for k in (
                        "samples",
                        "runs",
                        "first_passed",
                        "final_passed",
                        "reviewed",
                        "review_passed",
                        "repairs",
                    )
                },
            }
        )
    preferred, scores = {}, {}
    for name, routes in grades.items():
        ordered = sorted(routes, key=routes.__getitem__, reverse=True)
        scores[name] = routes[ordered[0]]
        if len(ordered) > 1 and scores[name] - routes[ordered[1]] >= 1 and scores[name] > 0:
            preferred[name] = ordered[0]
    details = {"category": category, "candidates": evidence} if evidence else {}
    return scores, preferred, details
