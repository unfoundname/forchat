"""Pair tool calls identically in the live projection and the final report."""
from __future__ import annotations

import ast
import hashlib
import json
import re
from contextlib import suppress

from .run_worker_trace import invocation_key, remember_invocation
from .tool_outcomes import action_result, goal_result, tool_execution
from .workflows.delivery.package_commands import package_invocation


def tool_arguments(event):
    value = event.get("arguments")
    if isinstance(value, str) and len(value) <= 500:
        # The compact event journal stores a bounded Python repr, not executable code.
        with suppress(ValueError, SyntaxError, RecursionError):
            value = ast.literal_eval(value)
    return value if isinstance(value, dict) else {}


def _facts(event, tool):
    row = {"ts": event.get("ts", 0), "tool": tool, "activity": "tools", "delivery": event.get("delivery", 1)}
    if tool in ("wait", "wait_workers"):
        args = tool_arguments(event)
        targets = args.get("worker_ids")
        row.update(activity="waiting", merging=args.get("merge") is True, any=args.get("until") == "any")
        if isinstance(targets, list):
            row["targets"] = [w for w in targets if isinstance(w, str) and re.fullmatch(r"[\w.-]{1,120}", w)]
            if len(targets) == len(row["targets"]) == 1 and not row["merging"]:
                row["target"] = row["targets"][0]
    elif tool in ("bash", "command"):
        args = tool_arguments(event)
        if args.get("background") is True and "preview" not in args:
            row["background"]=True
        if package_invocation(args.get("command")):
            row["activity"] = "packaging"
        if type(args.get("expected_exit")) is int:
            row["arguments"] = {"expected_exit": args["expected_exit"]}
    return row


def observe_invocation(pending, event, *, compact=False):
    """Return a paired result and the number of unresolvable records.

    Only structural fields of in-flight requests may be checkpointed. The full
    report also has access to the original tool arguments for legacy receipts.
    """
    kind = event.get("type")
    if (kind not in ("tool_call", "tool_result", "tool_rejected") or not isinstance(event.get("tool"), str)
            or kind == "tool_rejected" and event.get("reason") != "not_in_whitelist"):
        return None, 0
    wid = event.get("worker_id", "")
    tool, identity = invocation_key(event)
    delivery = event.get("delivery", 1)
    key = hashlib.sha256(json.dumps([wid, delivery, tool, identity]).encode()).hexdigest()
    if kind == "tool_call":
        remember_invocation(pending.setdefault(key, []), _facts(event, tool) if compact else event)
        return None, 0
    stack = pending.get(key)
    rejected = kind == "tool_rejected"
    if rejected and (identity is None or not stack or not stack[-1] or event.get("ts", 0) < stack[-1].get("ts", 0)):
        return None, 0
    if not stack:
        return None, 1
    call = stack.pop()
    if not stack:
        del pending[key]
    if not call:
        return None, 2
    action = "denied" if rejected else action_result(tool, call, event)
    started = call.get("ts", 0)
    return {
        "worker": wid, "tool": tool, "duration": max(0.0, float(event.get("ts", 0)) - float(started)),
        "outcome": tool_execution(tool, call, event, action=action),
        "action": action, "goal": goal_result(action), "id": identity, "delivery": delivery,
        **({"activity": call["activity"], "target": call.get("target"), "started": started} if compact else {}),
    }, 0


def execution_ratio(counts):
    executed = counts.get("ok", 0) + counts.get("failed", 0)
    return counts.get("ok", 0) / executed if executed else None


def preflight_refusal(event):
    """Only refusals without a tool call. Other diagnostic events already have a receipt."""
    if event.get("type") != "tool_rejected" or not event.get("tool"):
        return False
    if "before_call" in event:
        return event["before_call"] is True
    return (event.get("tool") == "run_checks" and event.get("tool_call_id") is not None
            and event.get("reason") in {"slice_reconciliation", "candidate_changed", "check_scope",
                                        "check_scope_baseline"})


def request_summary(counts, refused):
    total = sum(counts.get(k, 0) for k in ("ok", "failed", "invalid", "denied")) + refused
    return {"preflightRejected": refused, "settledRequests": total,
            "requestSuccessRate": counts.get("ok", 0) / total if total else None}


def _increment(bucket, key):
    bucket[key] = bucket.get(key, 0) + 1


def record_operation(row, event):
    op, unpaired = observe_invocation(row["open"], event, compact=True)
    row["unpaired"] += unpaired
    if not op and not preflight_refusal(event):
        return
    tool = op["tool"] if op else event["tool"]
    stats = row["tools"].setdefault(tool, {"execution": {}, "actions": {}, "seconds": 0.0})
    if not op:
        _increment(stats, "preflightRejected")
        return
    outcome, action = op["outcome"], op["action"]
    _increment(stats["execution"], outcome)
    _increment(stats["actions"], action)
    stats["seconds"] += op["duration"]
    if outcome in ("failed", "invalid", "denied") or action in ("command_failed", "check_failed"):
        row["issues"].append({"at": event["ts"], "delivery": op["delivery"], "tool": tool,
                              "outcome": outcome, "action": action})
        del row["issues"][:-12]
    if op.get("target") and outcome not in ("invalid", "denied"):
        wait = row["waits"].setdefault(op["target"], {"calls": 0, "seconds": 0.0, "longest": 0.0})
        wait["calls"] += 1
        wait["seconds"] += op["duration"]
        wait["longest"] = max(wait["longest"], op["duration"])
    receipt = event.get("delivery_command") or {}
    if not isinstance(receipt, dict) or receipt.get("record_argv"):
        return
    if (event.get("reused") or action in ("expected_negative", "pending")
            or outcome in ("invalid", "denied", "pending")):
        return
    files = receipt.get("outputs")
    packaged = isinstance(files, dict) and any(
        isinstance(path, str) and path.lower().endswith((".zip", ".exe", ".msi", ".msix", ".dmg", ".apk", ".appimage"))
        for path in files
    )
    if not (packaged or op["activity"] == "packaging" or package_invocation(receipt.get("argv"))):
        return
    revision = receipt.get("commit")
    revision = revision if isinstance(revision, str) and re.fullmatch("[a-f0-9]{40,64}", revision) else None
    row["packages"].append({"at": op["started"], "seconds": op["duration"], "delivery": op["delivery"],
                            "commit": revision, "action": action})
