"""Pure projection of each worker's current delivery from its append-only history."""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any, Iterable

from .task_board import TaskBoard
from .usage_projection import (
    add_measured_usage,
    measured_usage,
    start_usage_delivery,
    usage_cursors,
)

_TOOL_ENDED = frozenset({
    "tool_result", "tool_denied", "tool_rejected", "tool_error", "report_rejected",
    "worker_max_steps", "worker_error", "round_start", "worker_restarted",
})
WORKER_PENDING_EVENTS = frozenset({
    "worker_queued", "worker_followup_requested", "worker_followup_started", "worker_resumed",
})
_ACTIVE_WORKERS = {"pending", "queued", "running"}
_UNFINISHED = _ACTIVE_WORKERS | {"interrupted"}
_EXECUTION_ACTIVITY = {
    "assistant_message", "thinking", "report", "checks_result", "hygiene_result",
    "worker_started", "worker_done", "worker_restarted", "worker_error", "worker_status_updated",
    "worker_context", "worker_usage", "worker_artifact_written", "worker_hard_killed", "worker_killed_on_shutdown",
}


@dataclass
class RunCompletion:
    at: float
    order: int | None = None
    timestamp_repeated: bool = False


@dataclass
class WorkerEventView:
    event_count: int = 0
    workers: dict[str, dict[str, Any]] = field(default_factory=dict)
    finished: dict[str, Any] | None = None
    completion: RunCompletion | None = None
    completion_times: set[float] = field(default_factory=set)
    last_ts: float = 0
    last_execution_ts: float = 0
    phase_start: int = -1
    running_counts: list[tuple[float, int]] | None = None
    usage_state: dict = field(default_factory=usage_cursors)
    board: TaskBoard = field(default_factory=TaskBoard)
    jobs:dict = field(default_factory=dict)

    def _record_running_change(self, change: int | None, at: float) -> None:
        counts = self.running_counts
        if counts is None:
            return
        previous = counts[-1][1] if counts else 0
        current = 0 if change is None else previous + change
        if current == previous:
            return
        at = max(at, counts[-1][0]) if counts else at
        point = (at, current)
        if counts and counts[-1][0] == at:
            counts[-1] = point
        else:
            counts.append(point)

    def current_root(self) -> dict[str, Any] | None:
        roots = [row for row in self.workers.values()
                 if row["parent"] is None and row["created"] is not None]
        return max(roots, key=lambda row: max(row["created_order"], row["start_order"]), default=None)

    def latest_report(self, root_only: bool = False) -> dict[str, Any] | None:
        if root_only:
            latest = self.current_root()
            return (latest["report"] if latest is not None
                    and latest["report_order"] >= self.phase_start else None)
        rows = [row for row in self.workers.values() if row["report"] is not None
                and row["report_order"] >= self.phase_start]
        latest = max(rows, key=lambda row: row["report_order"], default=None)
        return latest["report"] if latest is not None else None


def _row(worker_id: str) -> dict[str, Any]:
    return {
        "id": worker_id, "template": "?", "parent": None, "depth": 0, "task": "", "scope": [],
        "status": "pending", "delivery": 1, "created": None, "start": None, "done": None,
        "name": None, "action": None, "open_tool": None,
        "report": None, "report_order": -1, "done_order": -1, "budget": {}, "budget_key": (0, 0, 0),
        "created_order": -1, "start_order": -1,
        "review_edit_order": -1, "force_stopped_delivery": None,
        "interrupted_at": None,
        "pending_messages": [], "workspace_path": None, "awaiting_followup": False,
    }


def _begin(row: dict[str, Any], event: dict, status: str) -> None:
    row.pop("accepted_review_commit", None)
    row.pop("execution_scope", None)
    row.pop("model_error", None)
    row.update(status=status, start=event, done=None, done_order=-1, report=None, report_order=-1, open_tool=None,
               interrupted_at=None)


def model_interruption(row, view):
    """Only the final unreported provider failure in the current delivery is resumable."""
    done = row.get("done") or {}
    order, kind = row.get("model_error", (-1, None))
    if (done.get("reason") in ("stream_failed", "partial_stream") and done.get("reported") is False
            and order > max(view.phase_start, row["start_order"]) and row["done_order"] > order
            and row["status"] == "failed"):
        return kind
    return None


def _model_error(event):
    if event.get("transport_interrupted") is True:
        return "network_interrupted"
    # Strict signatures from the pre-recovery journal. Tool output is never consulted.
    error = str(event.get("error", ""))
    if re.match(r"^ModelStreamError: (?:APIStatusError: )?Error code: 402\b", error, re.I):
        return "balance_required"
    if re.match(r"^(?:_RetryableStreamError|ModelStreamError|RetryableIncompleteModelStream): "
                r"(?:APIConnectionError|APITimeoutError|ConnectionError|TimeoutError): ", error):
        return "network_interrupted"
    if error == "ModelStreamError: RuntimeError: OpenAI Responses 流缺少结束事件":
        return "network_interrupted"
    return None


def worker_display_status(row):
    commit = (row["report"] or row["done"] or {}).get("review_commit")
    if row["status"] == "done" and commit and commit != row.get("accepted_review_commit"):
        return "awaiting_acceptance"
    return row["status"]


def worker_tool_snapshot(row: dict[str, Any] | None) -> dict | None:
    if not row or not (call := row.get("open_tool")):
        return None
    return {"name": call["tool"], "started_at": call.get("ts"),
            "arguments": str(call.get("arguments") or "")[:500]}


def worker_waiting_for_start(row: dict[str, Any]) -> bool:
    return (row["start"] or {}).get("type") in WORKER_PENDING_EVENTS


def _settled_stops(view: WorkerEventView) -> dict[str, dict[str, Any]]:
    return {
        wid: {**row, "status": "killed", "report": None, "report_order": -1, "open_tool": None}
        for wid, row in view.workers.items()
        if row["status"] in _UNFINISHED and row["force_stopped_delivery"] == row["delivery"]
    }


def observe_stopped_workers(view: WorkerEventView, executor: str | None) -> WorkerEventView:
    """Settle a host stop only when the execution scope is known to have ended."""
    if executor not in ("interrupted", "finished"):
        return view
    stopped = _settled_stops(view)
    return replace(view, workers={**view.workers, **stopped}) if stopped else view


def _settle_phase(view: WorkerEventView, at: float) -> None:
    for row in view.workers.values():
        if row["status"] in _ACTIVE_WORKERS:
            row.update(status="interrupted", report=None, report_order=-1, open_tool=None,
                       interrupted_at=at)
    view.workers.update(_settled_stops(view))
    view._record_running_change(None, at)


def _open_run(view: WorkerEventView, order: int) -> None:
    if view.finished is not None:
        view.phase_start = order
        view.finished = None
        view.completion = None


def project_worker_events(events: Iterable[dict[str, Any]], view: WorkerEventView | None = None) -> WorkerEventView:
    """Fold ordered events without deleting historical reports or resetting spend.

    An accepted follow-up invalidates the earlier delivery immediately, including
    when that execution's final events arrive after the request. Untagged legacy
    events are accepted except while a requested follow-up is awaiting dispatch.
    """
    view = view if view is not None else WorkerEventView()
    for order, event in enumerate(events, start=view.event_count):
        view.event_count = order + 1
        kind, timestamp = event.get("type"), float(event.get("ts") or 0)
        view.board.apply(event)
        if view.jobs and kind in ("run_resumed","run_finished","worker_hard_killed","worker_done","worker_killed_on_shutdown"):
            for job in view.jobs.values():
                if job["state"]=="running" and (kind.startswith("run_") or job["workerId"]==event.get("worker_id")):
                    job.update(state="interrupted",endedAt=timestamp)
        if kind == "run_resumed":
            # The old executor was last observed before the resume event.
            _settle_phase(view, view.last_execution_ts)
            view.last_execution_ts = 0
            view.finished = None
            view.completion = None
            view.phase_start = order
        view.last_ts = max(view.last_ts, timestamp)
        if kind == "run_finished":
            view.finished = event
            view.completion = RunCompletion(timestamp, order + 1, timestamp in view.completion_times)
            view.completion_times.add(timestamp)
            _settle_phase(view, max(view.last_execution_ts, timestamp))
            continue
        wid = event.get("worker_id")
        if kind == "handoffs_accepted":
            for owner,commit in event["commits"].items():
                if owner in view.workers:
                    view.workers[owner]["accepted_review_commit"] = commit
        if not wid:
            continue
        row = view.workers.setdefault(wid, _row(wid))
        if kind == "worker_services_bound" and event.get("delivery") == row["delivery"]:
            bindings = event.get("bindings") or {}
            row["execution_scope"] = {
                "id":event.get("scope_id"),
                "loop":bindings.get("agent_loop",{}).get("id"),
                "pipeline":[item["id"] for item in bindings.get("tool_pipeline",[])],
                "terminal":bindings.get("terminal",{}).get("id"),
                "compression":bindings.get("compression",{}).get("id"),
                "tools":list(event.get("tools",[])),
            }
        if kind == "worker_services_released" and (scope := row.get("execution_scope")):
            if event.get("scope_id") == scope["id"] and event.get("delivery") == row["delivery"]:
                row["execution_scope"] = {**scope, "released":event.get("clean")}
        if kind == "worker_error" and event.get("delivery", row["delivery"]) == row["delivery"]:
            row["model_error"] = order, _model_error(event)
        if kind == "worker_started":
            start_usage_delivery(view.usage_state, event)
        elif kind == "worker_usage":
            measured = measured_usage(view.usage_state, event)
            if measured is not None:
                add_measured_usage(row.setdefault("usage", {}), measured[0])
        was_running = row["status"] == "running"
        if event.get("delivery", row["delivery"]) == row["delivery"] and was_running:
            if kind == "tool_call" and isinstance(event.get("tool"), str) and event["tool"]:
                row["open_tool"] = event
            elif (kind in _TOOL_ENDED and not event.get("job_id")) or kind == "background_started":
                row["open_tool"] = None
        if kind == "worker_created":
            _open_run(view, order)
            row.update(created=event, template=event.get("template", "?"),
                       created_order=order,
                       parent=event.get("parent"), depth=int(event.get("depth", 0)),
                       task=str(event.get("task", "")), scope=list(event.get("scope") or []))
            binding = event.get("dispatch_preflight") or {}
            if (plan := event.get("parent_plan")) and row["parent"] in view.workers:
                view.workers[row["parent"]].setdefault("acceptance_plan", plan)
            if old := binding.get("replaces"):
                for key in binding.get("adopted", ()):
                    if key in view.workers and view.workers[key]["parent"] == old:
                        view.workers[key]["parent"] = wid
        elif kind=="task_claimed" and row["created"]:
            created=row["created"]
            bound={**(created.get("dispatch_preflight") or {}),**event["binding"]}
            row.update(task=event["task"],created={**created,"task":event["task"],
                "dedupe_key":"owner:"+event["work_id"],"dispatch_preflight":bound})
        elif kind=="background_started":
            view.jobs[event["job_id"]]={"id":event["job_id"],"command":event.get("command",""),"workerId":wid,"delivery":event["delivery"],
                                        "startedAt":event["ts"],"state":"running","callId":event.get("tool_call_id")}
        elif kind=="background_finished" and event.get("job_id") in view.jobs:
            view.jobs[event["job_id"]].update(state=event["status"],exitCode=event.get("exit_code"),
                                             elapsed=event.get("elapsed"),endedAt=event["ts"])
        elif kind=="worker_awakened":
            row["lastWake"]={"at":event["ts"],"reason":event["reason"],"elapsed":event["elapsed"]}
        elif kind == "workspace_worker":
            row["workspace_path"] = event.get("path")
        elif kind == "integration_checks_assigned" and event.get("scope"):
            previous = row.get("integration_plan", {}).get("binding_updates", {})
            row["integration_plan"] = {**event, "binding_updates": {**previous, **event.get("binding_updates", {})}}
        elif kind == "review_inputs_changed" and event.get("delivery") == row["delivery"]:
            row["review_edit_order"] = order
        elif kind == "worker_followup_requested":
            delivery = int(event.get("delivery", row["delivery"] if row["awaiting_followup"]
                                     else row["delivery"] + 1))
            if delivery < row["delivery"]:
                continue
            _open_run(view, order)
            if not row["awaiting_followup"] or delivery > row["delivery"]:
                _begin(row, event, "queued")
                row.update(name=None, action=None)
                row["pending_messages"] = []
                row["task"] = str(event.get("message") or row["task"])
            row.update(delivery=delivery, awaiting_followup=True)
            row["pending_messages"].append({"sender": event.get("sender", "host"),
                                             "text": str(event.get("message", "")),
                                             "input_seq": event.get("input_seq")})
        elif kind == "worker_followup_cancelled":
            if event.get("delivery", row["delivery"]) != row["delivery"]:
                continue
            _begin(row, row["start"] or event, event.get("status", "interrupted"))
            row.update(pending_messages=[], awaiting_followup=False, done_order=order)
        elif kind == "worker_started" or kind in WORKER_PENDING_EVENTS:
            delivery = int(event.get("delivery", row["delivery"]))
            if delivery < row["delivery"]:
                continue
            if delivery > row["delivery"]:
                row.update(name=None, action=None)
            _open_run(view, order)
            _begin(row, event, "running" if kind == "worker_started" else "queued")
            row["delivery"] = delivery
            row["template"] = event.get("template", row["template"])
            if event.get("task"):
                row["task"] = str(event["task"])
            if kind == "worker_started":
                row["start_order"] = order
            if kind in ("worker_followup_started", "worker_resumed", "worker_started"):
                row.update(pending_messages=[], awaiting_followup=False)
        elif kind == "worker_restarted" and event.get("task"):
            if event.get("delivery", row["delivery"]) != row["delivery"] or row["awaiting_followup"]:
                continue
            task = str(event["task"])
            if task != row["task"]:
                row["review_edit_order"] = order
            row.update(task=task, name=None, action=None)
        elif kind == "worker_status_updated" and event.get("delivery") == row["delivery"]:
            row.update({key: event[key] for key in ("name", "action") if event.get(key) is not None})
        elif kind == "worker_force_stopped":
            delivery = event.get("delivery", row["delivery"])
            if delivery == row["delivery"]:
                row["force_stopped_delivery"] = delivery
        elif kind in ("worker_done", "report", "worker_hard_killed", "worker_killed_on_shutdown"):
            delivery = int(event.get("delivery", row["delivery"]))
            if delivery > row["delivery"]:
                continue
            budget = ((event.get("report") or {}) if kind == "report" else event).get("budget") or {}
            position = ((budget.get("tokens") or [0])[0] or 0,
                        (budget.get("seconds") or [0])[0] or 0, delivery)
            if budget and position >= row["budget_key"]:
                row.update(budget=budget, budget_key=position)
            if delivery != row["delivery"]:
                continue
            if kind in ("worker_hard_killed", "worker_killed_on_shutdown"):
                _begin(row, row["start"] or event, "killed")
                row.update(done=event, done_order=order, pending_messages=[], awaiting_followup=False)
            elif row["awaiting_followup"]:
                continue
            elif kind == "report":
                report = event.get("report") or {}
                row.update(report=report, report_order=order)
                if event.get("task"):
                    row["task"] = str(event["task"])
            else:
                row.update(status=event.get("status", "failed"), done=event, done_order=order, open_tool=None)
        if event.get("delivery", row["delivery"]) == row["delivery"] and (
            kind in _EXECUTION_ACTIVITY or isinstance(kind, str) and kind.startswith(("round_", "tool_"))
        ):
            view.last_execution_ts = max(view.last_execution_ts, timestamp)
        is_running = row["status"] == "running"
        if is_running != was_running:
            view._record_running_change(1 if is_running else -1, view.last_execution_ts)
    return view
