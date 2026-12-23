"""Execution timings and delivery observations from the recorded run."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
from math import ceil, isfinite

from .primitives.usage_projection import (
    add_measured_usage,
    measured_price,
    measured_usage,
    start_usage_delivery,
    usage_cursors,
)
from .primitives.worker_events import WORKER_PENDING_EVENTS
from .run_operations import preflight_refusal


class RunTimings:
    def __init__(self) -> None:
        self.first_starts: dict[str, float] = {}
        self.first_verdicts: dict[str, str] = {}
        self.longest_queue: dict[str, float] = {}
        self.check_results: Counter[str] = Counter()
        self.tool_diagnostics: Counter[str] = Counter()
        self.preflight_rejected = 0
        self.dispatch_errors: set[tuple[str, int, str | int]] = set()
        self._usage = usage_cursors()
        self._measured: Counter[str] = Counter()
        self._costs: dict[str, float] = {}
        self._unpriced = 0
        self._queue: dict[str, float] = {}
        self._round: dict[str, tuple[int, float]] = {}
        self._delivery: dict[str, int] = {}
        self._queue_seconds: list[float] = []
        self._round_edges: Counter[float] = Counter()
        self._peak = 0
        self._paired = 0

    def _close_phase(self) -> None:
        # Half-open intervals: simultaneous finishes and starts have one net change.
        active = 0
        for at in sorted(self._round_edges):
            active += self._round_edges[at]
            self._peak = max(self._peak, active)
        self._round_edges.clear()
        self._queue.clear()
        self._round.clear()

    def collect(self, events: Iterable[dict]) -> Iterator[dict]:
        for event in events:
            self._observe(event)
            yield event
        self._close_phase()

    def _observe(self, event: dict) -> None:
        kind = event.get("type")
        if kind in {"run_started", "run_resumed", "run_finished"}:
            self._close_phase()
            return
        worker, at = event.get("worker_id"), event.get("ts")
        if not isinstance(worker, str) or not isinstance(at, (float, int)) or isinstance(at, bool) or not isfinite(at):
            return

        if kind == "worker_started":
            start_usage_delivery(self._usage, event)
        if kind == "worker_usage" and (record := measured_usage(self._usage, event)):
            counters, receipt = record
            add_measured_usage(self._measured, counters)
            if price := measured_price(receipt):
                currency, value = price
                self._costs[currency] = self._costs.get(currency, 0.0) + value
            else:
                self._unpriced += 1

        current = self._delivery.get(worker, 1)
        delivery = event.get("delivery", current)
        if type(delivery) is not int or delivery < current:
            return
        if delivery > current:
            self._queue.pop(worker, None)
            self._round.pop(worker, None)
            self._delivery[worker] = delivery
        if (kind == "tool_error" and event.get("tool") in ("dispatch", "spawn_batch")
                and not event.get("paired") and isinstance(event.get("tool_call_id"), (str, int))):
            self.dispatch_errors.add((worker, delivery, event["tool_call_id"]))

        if kind == "checks_result":
            reason = event.get("reason")
            if event.get("passed") is True:
                self.check_results["pass"] += 1
            elif reason in ("check_failed", "integration_missing", "check_unavailable", "receipt_unavailable"):
                self.check_results[reason] += 1
            else:
                self.check_results["other"] += 1
        elif kind in ("tool_error", "tool_rejected", "tool_denied"):
            self.tool_diagnostics[kind] += 1
            self.preflight_rejected += int(preflight_refusal(event))
        elif kind == "worker_queued":
            self._queue[worker] = at
            self._round.pop(worker, None)
        elif kind == "report" and delivery == 1:
            self.first_verdicts[worker] = (event.get("report") or {}).get("verdict", "")
        elif kind == "worker_started":
            self.first_starts.setdefault(worker, at)
            queued = self._queue.pop(worker, None)
            if queued is not None and at >= queued:
                delay = at - queued
                self._queue_seconds.append(delay)
                self.longest_queue[worker] = max(delay, self.longest_queue.get(worker, 0.0))
            self._round.pop(worker, None)
        elif kind in WORKER_PENDING_EVENTS or kind in {
            "worker_created", "worker_done", "worker_restarted", "worker_stop_requested",
            "worker_force_stopped", "worker_followup_cancelled", "worker_hard_killed",
            "worker_killed_on_shutdown", "worker_error", "worker_transient_retry", "worker_retry",
        }:
            self._queue.pop(worker, None)
            self._round.pop(worker, None)
        elif kind == "round_start":
            number = event.get("round")
            if type(number) is int:
                self._round[worker] = (number, at)
        elif kind == "round_finish":
            previous = self._round.get(worker)
            if previous is None or previous[0] != event.get("round"):
                return
            self._round.pop(worker)
            if at > previous[1]:
                self._round_edges[previous[1]] += 1
                self._round_edges[at] -= 1
                self._paired += 1

    def report_lines(self) -> list[str]:
        model = (f"`{self._peak}` ({self._paired} paired positive-duration rounds)"
                 if self._paired else "unavailable (no timed round pairs)")
        waits = sorted(self._queue_seconds)
        queue = (f"`{waits[ceil(.95 * len(waits)) - 1] * 1000:.1f}ms` ({len(waits)} paired starts)"
                 if waits else "unavailable (no paired starts)")
        lines = [f"- observed model-round overlap peak: {model}",
                 f"- queued-to-worker-start p95: {queue}"]
        usage = self._measured
        if usage["requests"]:
            incoming = usage["hit"] + usage["miss"] + usage["unknown"]
            lines.append(f"- 模型回执 {usage['requests']} 笔，输入 {incoming}（命中 {usage['hit']}，"
                         f"未命中 {usage['miss']}，未知 {usage['unknown']}），输出 {usage['output']}。")
            if self._costs:
                amounts = "、".join(f"{unit} {value:.6f}" for unit, value in sorted(self._costs.items()))
                lines.append(f"- 按回执逐笔累计 {amounts}（本地估算，未计价回执 {self._unpriced} 笔）。")
        return lines
