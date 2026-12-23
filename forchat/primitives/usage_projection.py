"""Read measured model usage from current receipts and older cumulative journals."""
from __future__ import annotations

from math import isfinite


def usage_cursors() -> dict:
    return {"workers": {}, "starting": {}, "deliveries": {}}


def start_usage_delivery(state: dict, event: dict) -> bool:
    worker = event["worker_id"]
    current = state["deliveries"].get(worker, 1)
    number = event.get("delivery", current)
    if type(number) is not int or number < current:
        return False
    state["deliveries"][worker] = number
    state["starting"][worker] = True
    return True


def _integer(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def measured_usage(state: dict, event: dict) -> tuple[dict[str, int], dict] | None:
    worker = event.get("worker_id")
    if not isinstance(worker, str):
        return None
    fields = ("prompt_tokens", "completion_tokens", "cache_hit_tokens", "cache_miss_tokens")
    counters = [_integer(event.get(key)) for key in fields]
    current_delivery = state["deliveries"].get(worker, 1)
    number = event.get("delivery", current_delivery)
    current = type(number) is int and number == current_delivery
    has_counters = any(key in event for key in fields)
    legacy = "receipt" not in event
    if legacy and not (current and has_counters):
        return None
    previous = state["workers"].get(worker, [0, 0, 0, 0])
    if current and has_counters:
        starting = state["starting"].pop(worker, False)
        # Older resumes can reset a whole budget. Single-counter drift does not.
        if starting and event.get("round") == 1 and all(counters[i] < previous[i] for i in (0, 1)):
            previous = [0, 0, 0, 0]
        state["workers"][worker] = [max(value, old) for value, old in zip(counters, previous)]
    if legacy:
        prompt, output, hit, miss = (max(0, value - old) for value, old in zip(counters, previous))
        receipt = {}
    else:
        receipt = event["receipt"]
        if not isinstance(receipt, dict):  # budget fallback had no provider receipt
            return None
        # A late receipt still records real use; it cannot reset a newer delivery's budget.
        prompt, output, hit, miss = (_integer(receipt.get(key)) for key in ("input", "output", "hit", "miss"))
    hit = min(prompt, hit)
    miss = min(prompt - hit, miss)
    return {"hit": hit, "miss": miss, "unknown": prompt - hit - miss, "output": output, "requests": 1}, receipt


def add_measured_usage(bucket: dict, counters: dict[str, int]) -> None:
    for name, value in counters.items():
        bucket[name] = bucket.get(name, 0) + value


def measured_price(receipt: dict) -> tuple[str, float] | None:
    """Keep the original currency. A price of zero requires a real receipt."""
    value, currency = receipt.get("cost"), receipt.get("currency")
    if (isinstance(currency, str) and currency.isascii() and currency.isalpha() and len(currency) == 3
            and isinstance(value, (float, int)) and not isinstance(value, bool) and 0 <= value < 1e100 and isfinite(value)):
        return currency.upper(), value
    return None
