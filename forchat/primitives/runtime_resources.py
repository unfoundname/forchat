"""Resource-limit audit events shared by Runtime."""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any


def request_header_fingerprints(messages, tools):
    """Identify changes to the actual request headers without logging their contents."""
    def digest(value):
        data = json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        return hashlib.sha256(data).hexdigest()
    return {"system_sha256": digest(messages[0] if messages and messages[0].get("role") == "system" else None),
            "tools_sha256": digest(tools)}


def active_model(runtime, worker):
    if routes := getattr(runtime, "worker_models", None):
        return routes.select(worker.template, (worker.dispatch_preflight or {}).get("model_choice"))
    return runtime


def account_report(runtime, worker):
    """Record final resource consumption on the delivery that incurred it."""
    budget = worker.budget
    worker.report.budget = budget.snapshot()
    # The prompt may span several rate windows or even a resume. The running
    # ledger already charged each turn at its actual rate, including compaction.
    if budget.spent_cost_usd or (runtime.pricing is not None and
                               runtime.pricing.cost(active_model(runtime, worker).model, 0, 0, 0, 0) is not None):
        worker.report.cost_usd = round(budget.spent_cost_usd, 8)


def provider_usage(raw: dict, estimated_output: int = 0) -> dict:
    """Keep response counters separate from fallback budget estimates."""
    def count(key: str, source: dict) -> int | None:
        value = source.get(key)
        return value if type(value) is int and value >= 0 else None

    prompt = count("prompt_tokens", raw)
    completion = count("completion_tokens", raw)
    hit = count("prompt_cache_hit_tokens", raw)
    miss = count("prompt_cache_miss_tokens", raw)
    details = raw.get("prompt_tokens_details")
    if hit is None and isinstance(details, dict):
        hit = count("cached_tokens", details)
        if hit is not None and miss is None and prompt is not None:
            miss = max(0, prompt - hit)
    hit = min(prompt or 0, hit or 0)
    miss = min((prompt or 0) - hit, miss or 0)
    receipt: dict | None = None
    if prompt is not None or completion is not None:
        receipt = {"input": prompt or 0, "output": completion or 0, "hit": hit, "miss": miss}
        if raw.get("transport") == "websocket":
            receipt.update(transport="websocket", incremental=raw.get("incremental") is True)
        if isinstance(details, dict) and (writes := count("cache_write_tokens", details)):
            receipt["write"] = min(writes, (prompt or 0) - hit)
            split = details.get("cache_write_tokens_details")
            if isinstance(split, dict) and (long := count("ttl_12h_tokens", split)):
                receipt["write_12h"] = min(long, receipt["write"])
    return {"prompt": prompt or 0, "completion": completion or estimated_output,
            "cache_hit": hit, "cache_miss": miss, "receipt": receipt}


def priced_usage(pricing, model, receipt, measured=None):
    writes = {}
    if receipt and receipt.get("write"):
        writes = {"cache_write_tokens": receipt["write"], "cache_write_12h_tokens": receipt.get("write_12h", 0)}
    counts = measured or tuple(receipt[key] for key in ("input", "output", "hit", "miss"))
    return pricing.cost(model, *counts, **writes)


def record_round_usage(runtime: Any, worker: Any, rnd: int, usage: dict, *, purpose: str = "") -> None:
    prompt, completion = usage["prompt"], usage["completion"]
    hit, miss = usage.get("cache_hit", 0), usage.get("cache_miss", 0)
    pricing = runtime.pricing
    target = active_model(runtime, worker)
    receipt = usage.get("receipt")
    cost = priced_usage(pricing, target.model, receipt, (prompt, completion, hit, miss)) if pricing is not None else None
    worker.budget.charge(tokens=prompt + completion, prompt_tokens=prompt, completion_tokens=completion,
                         cache_hit_tokens=hit, cache_miss_tokens=miss, cost_usd=cost or 0.0)
    runtime._charge_total(prompt + completion, cost)
    if not purpose and receipt is not None:
        worker.last_prompt_tokens = receipt["input"]
    currency = getattr(pricing, "currency", None)
    if receipt is not None and cost is not None and callable(currency):
        # A budget may substitute a conservative completion estimate when the
        # provider reports zero. Bill the receipt from its original counters.
        measured = tuple(receipt[key] for key in ("input", "output", "hit", "miss"))
        receipt_cost = cost if measured == (prompt, completion, hit, miss) else priced_usage(pricing, target.model, receipt)
        receipt = {**receipt, "cost": receipt_cost, "currency": currency(target.model)}
    runtime.log.append("worker_usage", worker_id=worker.id, delivery=worker.delivery, round=rnd, model=target.model,
                       **({"provider_id": target.provider_id} if target is not runtime else {}),
                       **({"purpose": purpose} if purpose else {}),
                       charged_tokens=worker.budget.spent_tokens, charged_cost=worker.budget.spent_cost_usd,
                       receipt=receipt, prompt_tokens=worker.budget.spent_prompt_tokens,
                       completion_tokens=worker.budget.spent_completion_tokens,
                       cache_hit_tokens=worker.budget.spent_cache_hit_tokens,
                       cache_miss_tokens=worker.budget.spent_cache_miss_tokens,
                       generation_seconds=round(worker.generation_seconds, 3))


def restore_resource_totals(runtime: Any, events: list[dict]) -> None:
    # A receipt can be on disk before the next message snapshot. Use monotonic
    # budget counters, not per-request receipts (which exclude budget estimates).
    for event in events:
        if event["type"] != "worker_usage" or not (worker := runtime.workers.get(event.get("worker_id"))):
            continue
        budget = worker.budget
        for field in ("prompt_tokens", "completion_tokens", "cache_hit_tokens", "cache_miss_tokens"):
            count = event.get(field)
            if type(count) is int and count >= 0:
                attr = "spent_" + field
                setattr(budget, attr, max(getattr(budget, attr), count))
        tokens = event.get("charged_tokens")
        if type(tokens) is not int:
            tokens = budget.spent_prompt_tokens + budget.spent_completion_tokens
        cost = event.get("charged_cost")
        if (type(cost) is int or type(cost) is float) and math.isfinite(cost) and cost >= 0:
            if tokens >= budget.spent_tokens and round(cost, 4) == budget.spent_cost_usd:
                # A report-only recovery may begin with its four-decimal display value.
                budget.spent_cost_usd = cost
            else:
                budget.spent_cost_usd = max(budget.spent_cost_usd, cost)
        budget.spent_tokens = max(budget.spent_tokens, tokens)
    runtime.total_tokens = sum(worker.budget.spent_tokens for worker in runtime.workers.values())
    runtime.total_cost_usd = sum(worker.budget.spent_cost_usd for worker in runtime.workers.values())
    runtime._budget_tripped = runtime._soft_budget_exhausted()
    if runtime.max_total_hard_tokens and runtime.total_tokens >= runtime.max_total_hard_tokens:
        runtime._hard_stopped = True
    for worker in runtime.workers.values():
        template = runtime.wf.workers.get(worker.template)
        if template is not None:
            limit = runtime._hard_worker_limit(template)
            if limit and worker.budget.spent_tokens >= limit:
                runtime._hard_workers.add(worker.id)


def log_resource_limits(log: Any, secret_names: list[str], memory_mb: int | None,
                        memory_job: Any | None, disk_limit_mb: int = 0) -> None:
    if secret_names:
        log.append("secrets_bound", names=sorted(secret_names))
    if memory_mb:
        log.append("memory_limit", mb=memory_mb, scope="per-child")
    if memory_job is not None:
        log.append("run_memory_job", enabled=True, scope="run")
    if disk_limit_mb:
        log.append("run_disk_limit", mb=disk_limit_mb, scope="workspace")
