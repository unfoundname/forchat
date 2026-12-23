"""Incremental read model for a single run's map, replay, trace and delivery."""
from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
from hashlib import sha256
from pathlib import Path
from threading import Lock
from uuid import uuid4

from .primitives.replay import Replay
from .primitives.run_delivery import RunDeliveryProjection, current_run_report
from .primitives.store import EventLog, appended_events
from .primitives.worker_events import (
    WorkerEventView,
    observe_stopped_workers,
    project_worker_events,
    worker_display_status,
    worker_waiting_for_start,
)
from .project_review_checkout import project_reviewer
from .project_task_workflow import combined_delivery_review
from .run_definition import load_definition
from .run_events import journal_continues
from .run_history import root_delivery_outcome
from .run_stage_reports import StageReports
from .run_worker_trace import REPAIR_EVENTS, TRACE_TYPES, verification_detail
from .runs import observed_executor_status
from .secrets_runtime import redact_secrets
from .text import clip_text

_TIMELINE = REPAIR_EVENTS | {
    "user_steering_queued", "user_steering", "worker_replaced",
    "board_published", "task_claimed", "worker_awakened", "background_started", "background_finished",
    "run_started", "run_finished", "run_resumed", "worker_created", "worker_started",
    "worker_queued", "worker_done", "worker_followup_requested", "worker_followup_started",
    "worker_followup_cancelled", "worker_resumed", "worker_restarted", "worker_hard_killed",
    "worker_killed_on_shutdown", "worker_stop_requested", "worker_error", "worker_status_updated",
    "worker_terminal_taken", "worker_terminal_returned",
    "report", "tool_call", "checks_result", "checks_invalidated", "worker_artifact_written",
    "spawn_rejected", "budget_exhausted", "report_rejected", "report_pending", "worker_delivery_preserved",
}

_REPORT_REJECTION_TEXT = {
    "invalid_arguments": "报告参数需要是一个对象。",
    "invalid_report": "报告字段不完整或格式有误。",
    "checks": "需要当前候选的通过检查结果。",
    "repair_checks": "最近一次返修检查未通过。",
    "check_handoff_invalidated": "开工时引用的验收回执已失效。",
    "required_review": "当前候选缺少通过的独立复核。",
    "artifact_reference": "报告引用的产物与派发声明不一致。",
    "artifact_unavailable": "至少一个声明的交付文件当前不可用。",
    "unknown_contract": "报告引用了未登记的契约。",
    "contract_version": "报告引用的契约版本已经变更。",
    "contract_reference_removed": "修正报告时仍需填写实际使用的契约。",
    "contract": "当前候选未通过契约检查。",
    "coverage": "当前候选未通过契约覆盖检查。",
    "hygiene": "当前候选缺少通过的仓库卫生检查。",
    "pending_input": "还有已接收的指令等待处理。",
    "unfinished_workers": "还有派发或续派的任务尚未汇合。",
    "min_children": "派发的子 Worker 尚未达到要求。",
    "min_writes": "落盘的交付文件尚未达到要求。",
}


class _RunIndex:
    def __init__(self):
        self.lock = Lock()
        self.reset()

    def reset(self):
        self.version = uuid4().hex
        self.files = {}
        self.offsets = {}
        self.timeline = []
        self.point_orders = []
        self.telemetry = {}
        self.offline_routes = set()
        self.assignment_names = {}
        self.trace_counts = {}
        self.view = WorkerEventView()
        self.deliveries = RunDeliveryProjection()
        self.review_workflow = None
        self.stages = StageReports()
        self.cached = None

    def apply(self, event):
        kind, wid = event.get("type"), event.get("worker_id")
        if kind in ("run_resumed", "run_finished"):
            self.offline_routes.clear()
        elif kind == "model_disconnected":
            self.offline_routes.add(event["route"])
        elif kind == "model_reconnected":
            self.offline_routes.discard(event["route"])
        previous_delivery = self.view.workers.get(wid, {}).get("delivery")
        trace_index = self.trace_counts.get(wid, 0)
        if wid and kind in TRACE_TYPES:
            self.trace_counts[wid] = trace_index + 1
        skipped_tool = (
            kind == "tool_rejected" and (event.get("reason") in ("stopped", "budget_hard")
                                         or isinstance(event.get("detail"), str))
            and isinstance(event.get("tool"), str) and isinstance(event.get("tool_call_id"), str)
            and type(event.get("delivery")) is int and event["delivery"] > 0
        )
        project_worker_events((event,), self.view)
        if kind == "handoffs_accepted":
            for owner in event["commits"]:
                row = self.view.workers.get(owner)
                if row:
                    self.timeline.append({"type":"handoff_accepted","ts":event["ts"],"worker_id":owner,
                                          "state":worker_display_status(row),"delivery":row["delivery"]})
                    self.point_orders.append(self.view.event_count)
        self.deliveries.apply(event)
        worker = self.view.workers.get(wid)
        if kind == "report":
            self.stages.collect(event, worker, self.view.event_count - 1)
        if worker is not None:
            if previous_delivery != worker["delivery"]:
                self.telemetry.pop(wid, None)
            meta = self.telemetry.setdefault(wid, {})
            if kind == "worker_status_updated" and isinstance(event.get("name"), str) and event["name"].strip():
                self.assignment_names.setdefault(wid, redact_secrets(event["name"].strip())[:80])
            if wid in self.assignment_names:
                meta["assignmentName"] = self.assignment_names[wid]
            if kind in TRACE_TYPES:
                meta["history_revision"] = self.view.event_count
            if not worker_waiting_for_start(worker) and event.get("delivery", worker["delivery"]) == worker["delivery"]:
                if kind == "worker_context" and isinstance(event.get("chars"), (int, float)):
                    meta["context_tokens_est"] = max(0, int(event["chars"] / 4))
                elif kind == "worker_usage" and (event.get("generation_seconds") or 0) > 0:
                    meta["tps"] = (event.get("completion_tokens") or 0) / event["generation_seconds"]
        usage = worker.get("usage") if kind == "worker_usage" and worker is not None else None
        if (not usage and not skipped_tool and kind not in _TIMELINE) or not isinstance(event.get("ts"), (float, int)):
            return
        point = {"type": kind, "ts": event["ts"]}
        if wid and kind in ("tool_call", "report"):
            point["traceIndex"] = trace_index
            if kind == "tool_call":
                point["tool"] = event.get("tool")
        if worker is not None:
            delivery = event.get("delivery")
            point.update(worker_id=wid, state=worker_display_status(worker),
                         delivery=delivery if type(delivery) is int and delivery > 0 else worker["delivery"])
        if kind == "worker_replaced":
            point.update(old=event.get("old"), new=event.get("new"))
        if kind in ("user_steering", "user_steering_queued"):
            point["inputSeq"] = event.get("input_seq")
        if kind == "worker_done" and isinstance(event.get("reported"), bool):
            point["reported"] = event["reported"]
        if kind == "worker_terminal_returned" and type(event.get("manual_commands")) is int:
            point["manualCommands"] = event["manual_commands"]
            point["workspaceChanges"] = event.get("workspace_changes", 0)
        if usage:
            point["usage"] = usage.copy()
        elif kind=="board_published":
            point.update(batch=event["batch"],detail=f"发布 {len(event['cards'])} 项需求")
        elif kind=="task_claimed":
            point.update(workId=event["work_id"],detail=event["task"][:240],choices=event.get("choices",[]))
        elif kind=="worker_awakened":
            point.update(reason=event["reason"],elapsed=event["elapsed"])
        elif kind in ("background_started","background_finished"):
            point.update(jobId=event["job_id"],detail=event["job_id"],status=event.get("status"),
                         exitCode=event.get("exit_code"),elapsed=event.get("elapsed"))
        elif kind == "worker_created":
            handoff = (event.get("dispatch_preflight") or {}).get("check_receipt") or {}
            if isinstance(handoff.get("worker_id"), str):
                point["receipt_from"] = handoff["worker_id"]
        if kind == "report":
            report = event.get("report") or {}
            point.update(verdict=report.get("verdict"), detail=str(report.get("summary") or "")[:220])
        elif kind in REPAIR_EVENTS:
            notes = [event.get("summary"), event.get("reason")]
            if event.get("resume_when"):
                notes.append(f"恢复条件：{event['resume_when']}")
            point["detail"] = clip_text("\n".join(dict.fromkeys(n for n in notes if isinstance(n, str) and n)),
                                        2400, "修复说明")
        elif kind == "report_pending":
            point.update(verification_detail(event))
        elif kind == "checks_result":
            point["passed"] = event.get("passed")
            if isinstance(event.get("reason"), str):
                point["reason"] = event["reason"]
            point.update(verification_detail(event))
        elif skipped_tool:
            tool, reason, call_id = event["tool"], event["reason"], event["tool_call_id"]
            point.update(tool=tool, reason=reason, tool_call_id=call_id, delivery=event["delivery"],
                         detail=f"tool={tool}\nreason={reason}\ntool_call_id={call_id}")
            point.update(verification_detail(event))
        elif kind == "spawn_rejected":
            note = "\n".join(value for value in (event.get("path"), event.get("detail"))
                             if isinstance(value, str) and value)
            point["detail"] = clip_text(note or str(event.get("reason") or ""), 2400, "派发说明")
        elif kind == "report_rejected":
            error = event.get("error")
            point["detail"] = (
                clip_text(error.strip(), 2400, "退回说明") if isinstance(error, str) and error.strip()
                else _REPORT_REJECTION_TEXT.get(str(event.get("reason") or ""), "报告未通过运行时检查。")
            )
        elif kind == "worker_delivery_preserved":
            artifacts = event.get("artifacts")
            count = len(artifacts) if isinstance(artifacts, list) else 0
            point.update(verdict=event.get("verdict", "PARTIAL"), detail=f"本轮未通过，已保留报告和 {count} 项产物。")
        else:
            note = (event.get("action") or event.get("tool") or event.get("path")
                    or event.get("task") or event.get("detail") or event.get("reason"))
            if note:
                point["detail"] = str(note)[:220]
        self.timeline.append(point)
        self.point_orders.append(self.view.event_count)

    def update(self, root):
        while True:
            try:
                segments = EventLog.journal_snapshot(root)
                files = {key: signature for _, key, signature in segments}
                if not journal_continues(self.files, files, offsets=self.offsets):
                    self.reset()
                if self.files == files:
                    return
                self.cached = None
                for path, key, signature in segments:
                    if self.files.get(key) != signature and self.offsets.get(key) != signature[0]:
                        for event in appended_events(path, self.offsets, expected=key, end=signature[0]):
                            self.apply(event)
                self.files = files
                return
            except FileNotFoundError:
                continue
            except Exception:
                self.reset()
                raise

    @staticmethod
    def _published_report(root, view):
        return current_run_report(root, view.completion, finished=view.finished,
                                  summary=str((view.latest_report(root_only=True) or {}).get("summary") or ""))

    def reports(self, root, identity):
        with self.lock:
            self.update(root)
            if identity is not None:
                return self.stages.markdown(identity)
            report = self._published_report(root, self.view)
            current_root = self.view.current_root()
            final_order = current_root["report_order"] if report and current_root and self.view.latest_report(root_only=True) else None
            return {"finalFile": "report.md" if report else None,
                    "finalSha256": sha256(report.content).hexdigest() if report else None,
                    "stages": self.stages.entries(final_order)}

    def _delivery(self, root, view):
        delivery = self.deliveries.result(view,root)
        for check in delivery["checks"]:
            if check["status"] in ("failed", "invalidated"):
                event = self.deliveries.check_event(check["worker"],check["number"])
                if event:
                    check.update(verification_detail(event))
        if view.finished and isinstance(view.finished.get("elapsed"),(int,float)):
            delivery["elapsed"] = view.finished["elapsed"]
        if not (root / "workflow.json").is_file():
            return delivery
        # Identify the configured signer from this run's frozen workflow. A
        # similarly named implementation task cannot stand in for that role.
        try:
            # A run's definition is frozen. Keep it with this event projection
            # so live graph updates only resolve the changing Worker instance.
            if self.review_workflow is None:
                self.review_workflow = load_definition(root / "workflow.json", run_snapshot=True)
            definition = self.review_workflow
            lead = combined_delivery_review(definition) or definition.workers[definition.entry]
            if lead.required_review:
                _, _, actor = project_reviewer(view, definition)
                review = {"template":lead.required_review, "status":"not_started"}
                if actor:
                    review.update(worker=actor["id"], number=actor["delivery"], status=actor["status"],
                                  verdict=(actor.get("report") or {}).get("verdict"))
                delivery["review"] = review
        except (ValueError, KeyError, RuntimeError, OSError, TypeError):
            pass  # A legacy or incomplete snapshot is not proof of a review.
        return delivery

    def snapshot(self, root, revision, executor):
        with self.lock:
            self.update(root)
            view = observe_stopped_workers(self.view, executor)
            graph_version = self.version if view is self.view else f"{self.version}-stopped"
            current = f"{graph_version}.{view.event_count}"
            finished = view.finished
            # The post-run report is published independently of the worker journal.
            report = self._published_report(root, view)
            report_file = "report.md" if report is not None else None
            if current == revision:
                return {"unchanged": True, "revision": current, "finished": finished is not None,
                        "report_file": report_file}
            if self.cached is None or self.cached["revision"] != current:
                graph = Replay.graph_view(view)
                graph["reconnecting"] = bool(self.offline_routes)
                outcome = root_delivery_outcome(view)
                for key in ("balanceCheckpoint", "networkCheckpoint"):
                    if key in outcome:
                        graph[key] = outcome[key]
                for node in graph["nodes"]:
                    node.update(self.telemetry.get(node["id"], {}))
                    if call := view.workers[node["id"]]["open_tool"]:
                        node.update(current_tool=call["tool"], current_tool_started_at=call.get("ts"))
                self.cached = {**graph, "timeline": self.timeline.copy(), "revision": current,
                               "finished": finished is not None,
                               "last_ts": self.view.last_ts,
                               "delivery": self._delivery(root, view)}
            snapshot = {**self.cached, "delivery": {**self.cached["delivery"], "report_file": report_file,
                                                    "report_source": report.path.name if report else None,
                                                    "report_sha256": sha256(report.content).hexdigest() if report else None}}
            if revision:
                version, _, count = revision.partition(".")
                if version == graph_version and count.isdecimal() and len(count) < 16 and int(count) <= view.event_count:
                    start = bisect_right(self.point_orders, int(count))
                    return {**snapshot, "timeline": self.timeline[start:], "append_to": revision}
            return snapshot


class RunWorkspaceIndex:
    def __init__(self):
        self._lock = Lock()
        self._recent = OrderedDict()

    def _index(self, root: Path):
        with self._lock:
            index = self._recent.pop(root, None) or _RunIndex()
            self._recent[root] = index
            if len(self._recent) > 6:
                self._recent.popitem(last=False)
            return index

    def snapshot(self, root: Path, revision=None, *, executor: str | None = None):
        return self._index(root).snapshot(root, revision, executor)

    def reports(self, root: Path, identity: str | None = None):
        return self._index(root).reports(root, identity)

    def graph(self, root, executor, timeline, revision):
        if timeline:
            snapshot = self.snapshot(root, revision, executor=executor)
            observed = observed_executor_status(executor, snapshot["finished"])
            return {**snapshot, "executor_status": observed, "finished": observed == "finished"}
        view = project_worker_events(EventLog.iter_existing(root))
        return Replay.graph_view(observe_stopped_workers(view, executor))
