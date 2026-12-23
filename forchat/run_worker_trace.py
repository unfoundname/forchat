"""Compact, incremental Worker trace with lazy access to the original journal rows."""
from __future__ import annotations

import os
from collections import defaultdict, deque
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Lock

from .command_result import shell_receipt
from .memory_store import contains_memory_credential
from .primitives.git_args import git_failure
from .primitives.jsonl import decode_jsonl_record
from .primitives.store import TOOL_EVENTS, EventLog, appended_events
from .run_events import journal_continues
from .secrets_runtime import redact_secrets
from .tool_aliases import current_tool_name
from .tool_outcomes import outcome_fields

_SHELL = {"command", "bash"}
REPAIR_EVENTS = {"report_repair_requested", "report_repair_blocked"}
_BOUNDARIES = {
    "round_start", "round_end", "worker_created", "worker_started", "worker_done", "worker_resumed",
    "worker_restarted", "worker_queued", "worker_followup_requested", "worker_followup_started",
    "worker_followup_cancelled", "worker_hard_killed", "worker_killed_on_shutdown",
}
TRACE_TYPES = _BOUNDARIES | TOOL_EVENTS | REPAIR_EVENTS | {
    "board_published", "task_claimed", "worker_awakened", "background_started", "background_finished",
    "thinking", "assistant_message", "worker_status_updated", "worker_artifact_written", "worker_error",
    "checks_result", "checks_invalidated", "report", "report_rejected", "report_pending", "worker_delivery_preserved",
    "spawn_rejected", "tool_rejected", "tool_denied", "tool_error", "user_steering_queued",
    "user_steering_cancelled", "user_steering", "worker_message", "worker_stop_requested", "budget_exhausted",
}
_FIELDS = ("type", "ts", "worker_id", "tool", "delivery", "round", "tool_call_id", "call_id", "invocation_id",
           "status", "name", "action", "parent", "task", "message", "text", "reason", "error", "summary", "path",
           "verdict", "passed", "detail", "result", "input_seq", "kind", "resume_when", "sender",
           "effective_cwd", "effective_path", "expected_exit", "tool_execution", "action_result",
           "job_id","work_id","batch","elapsed","exit_code","error_code")


def _display(value):
    if isinstance(value, str):
        text = redact_secrets(value)
        return "«redacted»" if contains_memory_credential(text) else text
    if isinstance(value, dict):
        return {k: "«redacted»" if contains_memory_credential(f"{k}=xxxxxxxx") else _display(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_display(item) for item in value]
    return value


def verification_detail(event):
    """One bounded, redacted projection for the project timeline and Worker trace."""
    source = event.get("missing" if event["type"] == "report_pending" else "detail")
    fields = {"detail": _display(source)[:1600]} if isinstance(source, str) else {}
    if event["type"] != "checks_result" or not isinstance(event.get("items"), list):
        return fields
    items = []
    for row in event["items"]:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            continue
        if row.get("status") not in ("pass", "fail", "not_run"):
            continue
        item = {"name": _display(row["name"])[:240], "status": row["status"]}
        for key in ("exit_code", "elapsed_ms"):
            if type(row.get(key)) is int:
                item[key] = row[key]
        if isinstance(row.get("error"), str) and row["error"]:
            item["error"] = _display(row["error"])[:420]
        items.append(item)
    if items:
        fields["items"] = items
    return fields


def _brief(event):
    brief = {k: _display(v)[:500] if isinstance(v, str) else v
             for k in _FIELDS if (v := event.get(k)) is not None and isinstance(v, (str, bool, int, float))}
    if event.get("parent") is None and "parent" in event:
        brief["parent"] = None
    if event["type"] == "worker_done" and isinstance(event.get("reported"), bool):
        brief["reported"] = event["reported"]
    if event["type"] in ("report_pending", "checks_result", "tool_rejected"):
        brief.update(verification_detail(event))
    args = event.get("arguments")
    if isinstance(args, dict):
        brief["arguments"] = {}
        for key in ("command", "args", "cwd", "path", "pattern", "target", "script"):
            value = args.get(key)
            if isinstance(value, list):
                value = " ".join(x for x in value if isinstance(x, str))
            if isinstance(value, str):
                brief["arguments"][key] = _display(value)[:500]
    elif isinstance(args, str):
        brief["arguments"] = _display(args)[:500]
    if (event.get("type") == "tool_result" and event.get("tool") == "git"
            and isinstance(event.get("result"), str) and git_failure(event["result"])):
        brief["passed"] = False
    if isinstance(report := event.get("report"), dict):
        brief["report"] = {k: _display(report[k])[:500] for k in ("summary", "verdict") if isinstance(report.get(k), str)}
    return brief


def _source_key(event):
    ids = tuple(event.get(k) for k in ("type", "worker_id", "ts", "delivery", "tool", "tool_call_id", "invocation_id", "call_id"))
    # The event writer uses this same 500-character representation for both journal streams.
    # It distinguishes different calls that happen to land at the same timestamp.
    payload = "arguments" if event["type"] == "tool_call" else "result"
    return (*ids, str(event.get(payload, ""))[:500])


def invocation_key(event):
    tool = event.get("tool")
    identity = next((event[k] for k in ("invocation_id", "tool_call_id", "call_id")
                     if type(event.get(k)) in (str, int)), None)
    return (current_tool_name(tool), identity)


def remember_invocation(pending, call):
    # Overlapping calls with the same legacy identity cannot be paired by position.
    if pending:
        pending[:] = [None] * (len(pending) + 1)
    else:
        pending.append(call)


def _command(event):
    args = event.get("arguments")
    value = args.get("command") if isinstance(args, dict) else None
    if isinstance(value, list) and all(isinstance(x, str) for x in value):
        return " ".join(value).replace("\r\n", "\n")
    if isinstance(value, str):
        return value.replace("\r\n", "\n")
    return None


@dataclass(frozen=True)
class _Location:
    identity: str
    begin: int
    end: int

    def read(self, paths):
        path = paths[self.identity]
        with path.open("rb") as handle:
            stat = os.fstat(handle.fileno())
            if self.identity != f"{stat.st_dev}:{stat.st_ino}":
                raise FileNotFoundError(path)
            handle.seek(self.begin)
            # A torn/invalid record immediately before ours may also be within this range.
            while handle.tell() < self.end:
                raw = handle.readline(self.end - handle.tell())
                if not raw:
                    break
                if (row := decode_jsonl_record(raw)) is not None:
                    return row
        raise OSError("Worker journal row is no longer readable")

    def source(self, paths):
        path = paths[self.identity]
        with path.open("rb") as handle:
            stat = os.fstat(handle.fileno())
            if self.identity != f"{stat.st_dev}:{stat.st_ino}":
                raise FileNotFoundError(path)
            remaining, lines, block = self.end, 0, b""
            while remaining:
                block = handle.read(min(512 * 1024, remaining))
                if not block:
                    raise OSError("Worker journal row was truncated")
                lines += block.count(b"\n")
                remaining -= len(block)
            return {"file": path.name, "line": lines + (not block.endswith(b"\n"))}


class _WorkerTrace:
    def __init__(self):
        self.lock = Lock()
        self.reset()

    def reset(self):
        self.files, self.offsets, self.paths = {}, {}, {}
        self.rows, self.locations, self.call_locations = [], [], {}
        self.pending_sources = defaultdict(deque)
        self.pending_calls = defaultdict(list)
        self.mail = {}
        self.delivery = self.round = None

    def apply(self, event, source):
        kind = event["type"]
        if kind == "worker_message_queued" and isinstance(event.get("input_seq"), int):
            self.mail[event["input_seq"]] = (event.get("sender"), event.get("chars"), _brief(event).get("text", ""))
            return
        if kind == "worker_message":
            sequence = event.get("input_seq")
            if sequence is None:
                matches = [seq for seq, item in self.mail.items() if item[:2] == (event.get("sender"), event.get("chars"))]
                sequence = matches[0] if len(matches) == 1 else None
                if len(matches) > 1:
                    for seq in matches:
                        self.mail.pop(seq)
            queued = self.mail.pop(sequence, None)
            if queued and not event.get("text"):
                event = {**event, "text": queued[2]}
        if kind not in TRACE_TYPES:
            return
        full = False
        matches = self.pending_sources.get(_source_key(event)) if kind in TOOL_EVENTS else None
        if matches:
            full = True
            source, brief, command = matches.popleft()
            if not matches:
                del self.pending_sources[_source_key(event)]
        else:
            brief, command = _brief(event), _command(event)
        index = len(self.rows)
        brief.update(traceIndex=index, fullTool=full)
        self.rows.append(brief)
        self.locations.append(source)
        delivery, round_no = event.get("delivery", self.delivery), event.get("round", self.round)
        if kind in _BOUNDARIES or (self.delivery is not None and delivery != self.delivery
                                  or self.round is not None and round_no != self.round):
            self.pending_calls.clear()
        self.delivery, self.round = delivery, round_no
        if not isinstance(event.get("tool"), str):
            return
        key = invocation_key(event)
        if kind == "tool_call":
            remember_invocation(self.pending_calls[key], (index, command, source))
        elif kind in {"tool_result", "tool_error", "tool_denied", "tool_rejected"}:
            if kind == "tool_error" and event.get("paired"):
                return
            if kind == "tool_rejected" and event.get("reason") in ("stopped", "budget_hard") and key[1] is not None:
                return  # Host skipped a not-yet-executed call at a budget or stop boundary.
            if key[1] is None:
                keys = [k for k in self.pending_calls if k[0] == key[0]]
                if len(keys) > 1:
                    for candidate in keys:
                        self.pending_calls.pop(candidate)
                    return
                if keys:
                    key = keys[0]
            pending = self.pending_calls.get(key)
            if not pending:
                return
            # A rejection can be logged one journal update before the result.
            # Only an unauthorized tool has no following invocation receipt.
            diagnostic = (kind in {"tool_denied", "tool_rejected"} and key[1] is not None
                          and event.get("reason") != "not_in_whitelist")
            matched = pending[-1] if diagnostic else pending.pop()
            if not pending:
                del self.pending_calls[key]
            if not matched:
                return
            call_index, command, call_location = matched
            brief["callTraceIndex"] = call_index
            if kind == "tool_result" and "tool_execution" not in brief:
                payload = source.read(self.paths) if full else event
                brief.update(outcome_fields(key[0], self.rows[call_index], payload))
            if kind == "tool_result" and key[0] in _SHELL:
                receipt = shell_receipt(command, source.read(self.paths) if full else event)
                if receipt:
                    brief["exitCode"] = receipt["exitCode"]
                    self.call_locations[index] = call_location

    def update(self, root, worker_id):
        # tools is durably appended before its summary; snapshot events first, then tools.
        events = EventLog.journal_snapshot(root)
        tools = EventLog.journal_snapshot(root, "tools")
        segments = tools + events
        files = {key: stamp for _, key, stamp in segments}
        if not journal_continues(self.files, files, offsets=self.offsets):
            self.reset()
        self.paths = {key: path for path, key, _ in segments}
        for stream, group in (("tools", tools), ("events", events)):
            for path, key, (size, _) in group:
                begin = self.offsets.get(key, 0)
                if begin == size:
                    continue
                for event in appended_events(path, self.offsets, expected=key, end=size, allow_unterminated=True):
                    end = self.offsets[key]
                    if event.get("worker_id") == worker_id and isinstance(event.get("type"), str):
                        location = _Location(key, begin, end)
                        if stream == "tools" and event["type"] in TOOL_EVENTS:
                            self.pending_sources[_source_key(event)].append((location, _brief(event), _command(event)))
                        elif stream == "events":
                            self.apply(event, location)
                    begin = end
                if self.offsets.get(key, 0) > begin:
                    # A writer can be halfway through its last JSON line at snapshot time.
                    # Revisit that tail instead of advancing past a record it has yet to finish.
                    self.offsets[key] = begin
        self.files = files

    def response(self, root, worker_id, index, at):
        with self.lock:
            while True:
                try:
                    self.update(root, worker_id)
                    def visible(row):
                        return at is None or type(row.get("ts")) in (int, float) and row["ts"] <= at
                    if index is None:
                        return {"events": [row for row in self.rows if visible(row)]}
                    if index < 0 or index >= len(self.rows) or not visible(self.rows[index]):
                        return None
                    row = self.locations[index].read(self.paths)
                    detail = {"event": _display(row), "fullTool": self.rows[index]["fullTool"],
                              "source": self.locations[index].source(self.paths)}
                    for field in ("tool_execution", "action_result"):
                        if field in self.rows[index]:
                            detail["event"][field] = self.rows[index][field]
                    if index in self.call_locations:
                        command = _command(self.call_locations[index].read(self.paths))
                        receipt = shell_receipt(command, row)
                        if receipt:
                            detail["resultDetail"] = _display(receipt)
                    return detail
                except FileNotFoundError:
                    # A writer rotated after our snapshot; rediscover the same inode at its new path.
                    self.reset()
                    if not root.is_dir():
                        raise
                    continue
                except Exception:
                    self.reset()
                    raise


@lru_cache(maxsize=6)
def worker_trace_index(root: Path, worker_id: str):
    return _WorkerTrace()
