"""Shared recovery decisions. Drivers own I/O and lifecycle, never reinterpret verdicts."""
from __future__ import annotations

import re

from .runtime_errors import (
    IncompleteConnectionLost,
    IncompleteModelStream,
    ModelConnectionLost,
    ModelStreamError,
    RetryableModelStreamError,
)

RETRY_DELAYS = (1.5, 3.0, 6.0, 12.0, 24.0, 30.0)


def retry_delay(failures):
    """Pace later requests without turning a transient failure into a failed delivery."""
    return RETRY_DELAYS[min(failures, len(RETRY_DELAYS)) - 1]


def connection_lost(exc):
    if isinstance(exc, (ModelConnectionLost, IncompleteConnectionLost, ConnectionError, TimeoutError)):
        return True
    if type(exc).__name__ in ("APIConnectionError", "APITimeoutError"):
        return True
    return (isinstance(exc, RetryableModelStreamError)
            and str(exc).startswith(("APIConnectionError:", "APITimeoutError:", "ResponseDisconnected:")))


def is_transient_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    if (getattr(exc, "code", None) == "insufficient_quota" or "insufficient_quota" in text
            or "insufficient balance" in text or "余额不足" in text):
        return False
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status in (408, 429) or 500 <= status <= 599
    if isinstance(exc, RetryableModelStreamError) or connection_lost(exc):
        return True
    if isinstance(exc, (ModelStreamError, ValueError, TypeError)):
        return False
    name = type(exc).__name__.lower()
    if any(token in name for token in ("connection", "timeout", "ratelimit", "throttled")):
        return True
    return bool(re.search(r"(?:^|http(?:/\d(?:\.\d)?)?\s+|status(?: code)?[:= ]+|error code[:= ]+)"
                          r"(?:408|429|5\d\d)\b", text)) or any(token in text for token in (
        "connection error", "connection reset", "timed out", "timeout",
        "temporarily unavailable", "rate limit",
    ))


def request_retry(error, *, published, cancelled):
    """Return recovery mode. Replaying visible deltas or rejected requests is unsafe."""
    if cancelled or published or not is_transient_error(error):
        return "stop"
    if connection_lost(error):
        return "reconnect"
    return "retry"


def model_end(error):
    if isinstance(error, IncompleteModelStream):
        return "partial_stream"
    if isinstance(error, ModelStreamError):
        return "stream_failed"
    return "error"


def agent_action(kind, unanswered):
    # A length boundary is a continuation of the same delivery. Only an
    # explicit stop, a real budget or a terminal error may end it.
    if kind == "proposal":
        return "execute"
    if kind == "text" and unanswered > 2:
        return "stop"
    return "model"


def direct_recovery(truncations):
    """Switch to a smaller complete action until the next complete reply."""
    return truncations >= 2


def restart_worker(reason, used, allowed):
    return reason == "error" and used < allowed


def continue_delivery(*, enabled, passed, stopped, expired, reason):
    terminal = {"error", "budget_hard", "wall_clock", "stopped", "repair_stalled",
                "workspace_unavailable", "partial_stream", "stream_failed"}
    return enabled and not (passed or stopped or expired or reason in terminal)


def needs_repair(*, failed, verification_only, pending, actionable):
    """Leave terminal verdicts to the caller when work is externally blocked or read-only."""
    return not verification_only and (pending or (failed and actionable))


def repair_batches(findings, owners):
    """Group explicit failures once per unambiguous owner and delivery.

    Unverified or shared goals require a coordinator's diagnosis. Never fan
    them out speculatively, or repeat the whole assignment.
    """
    batches: dict[tuple[str, int], dict[str, str]] = {}
    for name, result in findings.items():
        available = owners.get(name, {})
        if result.get("status") != "failed" or len(available) != 1:
            continue
        observation = result.get("observation")
        if not isinstance(observation, str) or not observation.strip():
            continue
        owner, delivery = next(iter(available.items()))
        batches.setdefault((owner, delivery), {})[name] = observation
    return batches


def repeated_report(repeats):
    """Only applies to an identical rejected report with unchanged inputs and feedback."""
    if repeats >= 3:
        return "stalled"
    return "warn" if repeats == 2 else "continue"
