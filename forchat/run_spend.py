"""Durable, optional model cap for a run with a fixed model route and pricing."""

from __future__ import annotations

import json
import math
import os
import threading
from decimal import Decimal
from functools import lru_cache
from uuid import uuid4

from .model_actions import output_options
from .primitives.runtime_errors import ModelStreamError
from .primitives.runtime_resources import priced_usage, provider_usage
from .providers.responses import ResponseRejected


def _amount(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("运行费用记录无效")
    return Decimal(str(value))


def _debits(path, opening, reserve):
    if path.resolve() != path.absolute():
        raise ValueError("费用记录路径无效")
    total = peak = opening
    pending = {}
    seen = set()
    if path.exists():
        with path.open("rb") as ledger:
            for line in ledger:
                row = json.loads(line)
                ident = row["id"]
                amount = _amount(row["amount"])
                if row["op"] == "reserve":
                    if (amount != reserve and row.get("basis") != "request") or ident in seen or not amount:
                        raise ValueError("费用预留记录不匹配")
                    seen.add(ident)
                    pending[ident] = amount
                elif row["op"] == "settle" and ident in pending:
                    del pending[ident]
                    total += amount
                else:
                    raise ValueError("费用回执缺少对应预留")
                peak = max(peak, total + sum(pending.values(), Decimal(0)))
    held = sum(pending.values(), Decimal(0))
    return total + held, held, peak


@lru_cache(maxsize=64)
def _snapshot(path, opening, reserve, identity):
    return _debits(path, opening, reserve)


def budget_summary(directory, diagnostics):
    """Show the dollar ceiling independently of receipt-only cost projections."""
    policy = directory / "model-budget.json"
    if not policy.exists():
        return None
    try:
        if policy.resolve() != policy.absolute():
            raise ValueError("费用记录路径无效")
        config = json.loads(policy.read_bytes())
        limit = _amount(config["limit"])
        opening = _amount(config["opening"])
        reserve = _amount(config.get("per_request", config["limit"]))
        path = directory / "model-debits.jsonl"
        if path.exists():
            stat = path.stat()
            identity = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
            total, held, peak = _snapshot(path, opening, reserve, identity)
        else:
            total, held, peak = opening, Decimal(0), opening
        measured = _amount(diagnostics["usage"]["costs"].get("USD", 0))
        active = held if diagnostics["active"] else Decimal(0)
        return {
            "limit": float(limit), "exposure": float(total), "remaining": float(max(0, limit - total)),
            "inFlight": float(active), "peak": float(peak),
            "unconfirmed": round(float(max(0, total - measured - active)), 8),
        }
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
        return {"unavailable": True}


class RunSpend:
    """The execution lock gives one process ownership. Threads reserve before sending."""

    @classmethod
    def load(cls, directory, pricing):
        policy = directory / "model-budget.json"
        if not policy.exists():
            return None
        if policy.resolve() != policy.absolute() or not pricing:
            raise ValueError("运行费用上限或价目表不可用")
        return cls(directory, pricing, json.loads(policy.read_bytes()))

    def __init__(self, directory, pricing, config):
        self.pricing = pricing
        self.key = config["key"]
        model = self.key.partition(":")[2]
        self.limit = _amount(config["limit"])
        self._spent = _amount(config["opening"])
        self.reserve = _amount(config.get("per_request", config["limit"]))
        self.cv = threading.Condition()
        self.pending = {}
        self.path = directory / "model-debits.jsonl"
        if not self.reserve or pricing.currency(model) != "USD" or not pricing.cost(model, 0, 1000):
            raise ValueError("缺少固定模型的美元价格或请求预留额")
        # Prior outstanding requests remain charged against the cap on restart.
        self._spent, _, _ = _debits(self.path, self._spent, self.reserve)

    @property
    def spent(self):
        return float(self._spent)

    def _write(self, ident, op, amount, **fields):
        record = json.dumps({"op": op, "id": ident, "amount": float(amount), **fields})
        with self.path.open("ab") as out:
            out.write((record + "\n").encode("utf8"))
            out.flush()
            os.fsync(out.fileno())

    def _quote(self, model, size, available):
        if not size:
            return self.reserve, None
        inputs, maximum = size

        def quote(outputs):
            return _amount(self.pricing.cost(model, inputs, outputs, 0, inputs, cache_write_tokens=inputs))

        whole = quote(maximum)
        if whole <= available or self.pending:
            return whole, None
        # Only a user-specified hard ceiling can reduce an otherwise native request.
        low, high = 0, maximum
        while low < high:
            mid = (low + high + 1) // 2
            if quote(mid) <= available:
                low = mid
            else:
                high = mid - 1
        return (quote(low), low) if low else (whole, None)

    def _acquire(self, cancel, model, size):
        with self.cv:
            while True:
                if cancel and cancel.is_set():
                    raise ModelStreamError("已停止等待模型预算")
                available = self.limit - self._spent - sum(self.pending.values(), Decimal(0))
                amount, output = self._quote(model, size, available)
                if 0 < amount <= available:
                    ident = uuid4().hex
                    self._write(ident, "reserve", amount, **({"basis": "request"} if size else {}))
                    self.pending[ident] = amount
                    return ident, amount, output
                if not self.pending:
                    raise ModelStreamError(
                        f"模型预算剩余 {self.limit - self._spent} 美元，不足以预留本次请求。"
                    )
                self.cv.wait(0.2)

    def run(self, target, request, cancel, *, messages=None, tools=None):
        if getattr(target, "key", None) != self.key:
            raise ModelStreamError("预算绑定的模型与本次请求不符")
        estimate = getattr(getattr(target, "provider", None), "request_size", None)
        size = estimate(target.model, messages, tools) if messages is not None and callable(estimate) else None
        ident, amount, maximum = self._acquire(cancel, target.model, size)
        token = output_options.set(output_options.get()._replace(max_output_tokens=maximum))
        outcome = "unknown"
        try:
            for chunk in request():
                raw = chunk.get("usage") or {}
                if all(type(raw.get(k)) is int and raw[k] >= 0 for k in ("prompt_tokens", "completion_tokens")):
                    usage = provider_usage(raw)
                    amount = _amount(priced_usage(self.pricing, target.model, usage["receipt"]))
                    outcome = "receipt"
                yield chunk
        except (ModelStreamError, ResponseRejected) as exc:
            if outcome != "receipt" and getattr(exc, "not_submitted", False):
                amount = Decimal(0)
                outcome = "not_submitted"
            raise
        finally:
            output_options.reset(token)
            with self.cv:
                try:
                    self._write(ident, "settle", amount, outcome=outcome)
                except OSError:
                    self._spent = self.limit
                    raise
                finally:
                    self._spent += amount
                    del self.pending[ident]
                    self.cv.notify_all()
