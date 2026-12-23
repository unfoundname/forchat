"""StateMixin：续跑恢复、plan 状态、执行快照、运行指标。"""
from __future__ import annotations

import copy
import json
import os
import time
from pathlib import Path
from typing import Any

from ..primitives.check_receipt import effective_check_scope, restore_check_receipt
from ..primitives.run_delivery import RunDeliveryProjection
from ..primitives.runtime_compact import _message_chars
from ..primitives.runtime_launch import (
    restore_dispatch_evidence,
    restore_launch_input,
    restore_spawn_keys,
)
from ..primitives.runtime_recovery import journal_revision
from ..primitives.runtime_resources import restore_resource_totals
from ..primitives.store import append_jsonl_record, decode_jsonl_record
from ..primitives.types import Budget, Report, WorkerInstance
from ..primitives.worker_events import (
    model_interruption,
    project_worker_events,
    worker_tool_snapshot,
)
from ..primitives.workspace import worker_workspace
from .delivery.workbench_revision import apply_workbench_revision
from .runtime_host import WorkflowHost
from .runtime_updates import restore_work_updates


class StateMixin(WorkflowHost):

    _input_seq: int
    _seq: int
    _restore_revision: list[tuple] | None

    def _validate_service_bindings(self, target=None):
        """A direct/CLI resume must honor the same per-worker identity as a server resume."""
        for wid, recorded in self._restored_services.items():
            if target is not None and wid != target.id:
                continue
            worker = self.workers.get(wid)
            if worker and self.providers.for_worker(self.wf.name,worker.template).snapshot() != recorded:
                raise ValueError(f"{wid} 的服务绑定与原运行不同，无法将原上下文交给新提供方。")

    def _restore(self) -> None:
        """Restore the current delivery using the same event projection as readers."""
        revision = journal_revision(self)
        events = self.log.read()
        self._restored_services = {e["worker_id"]:e["bindings"] for e in events
                                   if e["type"] == "worker_services_bound" and e.get("bindings")}
        view = project_worker_events(events)
        self._board=view.board
        launches = restore_dispatch_evidence(self, events, view)
        phase_start: float | None = None
        activity = 0.0
        queued_inputs: dict[str, list[dict]] = {}
        delivery_history = RunDeliveryProjection()
        published_artifacts: dict[tuple[str, int], list[str]] = {}
        command_plans = {}
        for event in events:
            delivery_history.apply(event)
            if event["type"] == "worker_artifact_written":
                receipt_id = (event["worker_id"], event.get("delivery", 1))
                published_artifacts.setdefault(receipt_id, []).append(event["path"])
            if event["type"] == "command_plan_bound":
                command_plans[event["worker_id"]] = (event["delivery"], event["command_plan"])
            if event.get("type") in ("user_steering_queued", "worker_message_queued") and event.get("input_seq"):
                self._input_seq = max(self._input_seq, int(event["input_seq"]))
                queued_inputs.setdefault(event["worker_id"], []).append({key: event[key] for key in (
                    "input_seq", "kind", "sender", "text", "followup_scope") if key in event})
                if event.get("command_plan"):
                    command_plans[event["worker_id"]] = (event["delivery"], event["command_plan"])
            elif event["type"] == "user_steering_cancelled":
                wid, sequence = event.get("worker_id"), event.get("input_seq")
                if wid in queued_inputs:
                    queued_inputs[wid] = [item for item in queued_inputs[wid]
                                          if item["kind"] != "resume" or item["input_seq"] != sequence]
            if event.get("type") == "run_finished":
                if "phase_elapsed" in event:
                    self._elapsed_before = float(event.get("elapsed", 0))
                else:
                    self._elapsed_before += float(event.get("elapsed", 0))
                phase_start = None
                activity = 0.0
                for key in ("hard_stop_count", "contract_violation_count"):
                    field = "budget_hard_stops" if key == "hard_stop_count" else "contract_violations"
                    value = int(event.get(field, 0))
                    setattr(self, key, value if event.get("counters_cumulative") else getattr(self, key) + value)
            elif event.get("type") == "budget_hard_stop":
                if event.get("scope") == "run":
                    self._hard_stopped = True
                elif event.get("worker_id"):
                    self._hard_workers.add(event["worker_id"])

            elif event.get("type") == "run_resumed":
                self._round_limits.update(event.get("round_limits") or {})
                phase_start = activity = float(event["ts"])
                self._elapsed_before = max(self._elapsed_before, float(event.get("elapsed_before", 0)))
                if "token_limit" in event:
                    self.max_total_tokens = int(event["token_limit"])
            elif event.get("type") == "worker_created" and event.get("parent") is None and phase_start is None:
                phase_start = activity = float(event["ts"])
            if phase_start is not None and (event["type"].startswith(("worker_", "round_", "tool_"))
                                           or event["type"] in ("pause_requested", "assistant_message")):
                activity = max(activity, float(event["ts"]))
        if phase_start is not None:
            self._elapsed_before += max(0, activity - phase_start)
        root = view.current_root()
        self._root_id = root['id'] if root is not None else None
        for wid, row in view.workers.items():
            if row['created'] is None:
                continue
            tpl = self.wf.workers.get(row['template'])
            item = WorkerInstance(
                id=wid, template=row['template'], task=row['task'],
                parent_id=row['parent'], depth=row['depth'], scope=row['scope'],
                status=row['status'], delivery=row['delivery'],
                budget=copy.deepcopy(tpl.budget) if tpl else Budget(),
                check_scope=row["created"].get("check_scope"),
                dispatch_preflight=row["created"].get("dispatch_preflight"),
                facts_owner=row["created"].get("facts_owner") or "",
                worktree_ref=row["created"].get("worktree_ref") or "",
            )
            snapshot = self.load_worker_state(wid) or {}
            item.restore_published_tools(snapshot)
            execution = snapshot.get('execution') or {}
            if execution:
                item.restore_execution_state(execution)
                if int(execution.get("delivery", 1)) < row["delivery"]:
                    item.task = row["task"]
            else:
                item.budget.restore_spend(row['budget'])
            # The first child can already be durable while the parent's last
            # execution snapshot still predates the dispatch.
            restore_work_updates(self, item, row, view)
            if plan := row.get("acceptance_plan"):
                item.dispatch_preflight = {**(item.dispatch_preflight or {}), **plan}
            item.delivery = max(row['delivery'], item.delivery)
            start = row['start'] or {}
            if (item.dispatch_preflight and start.get('delivery') == item.delivery
                    and 'output_baseline' in start):
                item.dispatch_preflight = {
                    **item.dispatch_preflight, 'output_baseline': start['output_baseline'],
                    'output_baseline_delivery': item.delivery,
                }
            if plan := row.get("integration_plan"):
                updates=dict(plan.get("binding_updates",{}))
                if plan.get("delivery",1)!=item.delivery:
                    updates.pop("output_baseline",None)
                item.check_scope = plan["scope"]
                item.dispatch_preflight = {**(item.dispatch_preflight or {}), **updates,
                    "check_scope_baseline":plan["baseline"], plan.get("case_field", "acceptance_cases"):plan["cases"]}
            if item.delivery > int(execution.get("delivery", 1)):
                item.report_draft = {}
                item.pending_repair = {}
                item.written_paths = []
                item.repair_progress = {}
            if not item.last_instruction:
                for message in reversed(queued_inputs.get(wid, [])):
                    if (message['input_seq'] <= item.input_seq
                            and self._is_control_sender(item, message.get('sender'))):
                        item.last_instruction = message['text']
                        break
            self._saved_input_seq[wid] = item.input_seq
            item.workspace_path = item.workspace_path or row['workspace_path'] or ''
            item.report = Report.from_dict(row['report'], wid) if row['report'] is not None else None
            if item.delivery > row['delivery']:
                item.status, item.report = 'interrupted', None
            if (row["force_stopped_delivery"] == item.delivery
                    and item.status in ('pending', 'queued', 'running', 'interrupted')):
                item.status, item.report = 'killed', None
            for message in row['pending_messages'] if execution.get('delivery', 1) < row['delivery'] else []:
                if not message.get('input_seq'):
                    self._mailbox(wid).put({'kind': 'message', **message})
            unread = [message for message in queued_inputs.get(wid, []) if message['input_seq'] > item.input_seq]
            if unread and item.status != 'killed':
                # A late notice during a provider outage belongs to the same unfinished delivery.
                if item.status in ('done', 'failed') and not model_interruption(row, view):
                    item.delivery += 1
                    if (unread[0].get("kind") == "message"
                            and self._is_control_sender(item, unread[0].get("sender", "host"))):
                        item.task = unread[0]["text"]
                item.status, item.report = 'interrupted', None
                for message in unread:
                    self._mailbox(wid).put(message)
            plan_delivery, command_plan = command_plans.get(wid, (0, None))
            if command_plan and plan_delivery <= item.delivery and item.status != "killed":
                apply_workbench_revision(item, command_plan)
            if item.status in ('pending', 'queued', 'running', 'interrupted'):
                item.status = 'interrupted'
                item.report = None
                self._interrupted.append(wid)
                restore_launch_input(self, item, row, snapshot, launches)
            item.artifacts = []
            for artifact in published_artifacts.get((wid, item.delivery), ()):
                item.remember_artifact(artifact)
            if item.report is not None and (proof := delivery_history.current_check_state(wid, item.delivery)):
                item.check_receipt = restore_check_receipt(
                    worker_workspace(self, item), effective_check_scope(item, tpl), proof,
                )
                if item.check_receipt is not None:
                    item.checks_passed = True
            self.workers[wid] = item
            digits = wid[1:].split('-', 1)[0]
            if digits.isdigit():
                self._seq = max(self._seq, int(digits))
        if not self.workers:
            self._restore_revision = revision
            return
        restore_resource_totals(self, events)
        self._restored = list(self.workers)
        restore_spawn_keys(self, events, view.workers)
        if self._first_turn_recovery is not None:
            self._first_turn_recovery.load_history(self, view.workers)
        self._restore_revision = revision

    # ------------------------------------------------------------------ 状态
    @property
    def interrupted(self) -> list[str]:
        """上次运行中断（没有 worker_done）的 worker id。"""
        return list(self._interrupted)

    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.is_file():
            return {}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}
    def _save_state(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    # ------------------------------------------------------------------ 每个 worker 自己的 notes / plan
    def notes_path(self, worker_id: str) -> Path:
        return self.dir / "notes" / f"{worker_id}.json"

    def plan_path(self, worker_id: str) -> Path:
        return self.dir / "plans" / f"{worker_id}.json"

    def plan_history_path(self, worker_id: str) -> Path:
        return self.dir / "plans" / f"{worker_id}.history.jsonl"

    def load_plan_history(self, worker_id: str) -> list[dict[str, Any]]:
        path = self.plan_history_path(worker_id)
        if not path.is_file():
            return []
        items: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                items.append(data)
        return items

    def append_plan_history(self, worker_id: str, plan: dict[str, Any]) -> None:
        path = self.plan_history_path(worker_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            limit = max(1, min(500, int(os.environ.get("FORCHAT_PLAN_HISTORY_MAX", "50"))))
        except ValueError:
            limit = 50
        lines = []
        if path.is_file():
            lines = [line for line in
                     path.read_text(encoding="utf-8", errors="replace").splitlines()
                     if line.strip()]
        lines.append(json.dumps(plan, ensure_ascii=False))
        if len(lines) > limit:
            lines = lines[-limit:]
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tmp.replace(path)

    def load_notes(self, worker_id: str) -> dict[str, Any]:
        return self._load_worker_json(self.notes_path(worker_id))

    def save_notes(self, worker_id: str, notes: dict[str, Any]) -> None:
        self._save_worker_json(self.notes_path(worker_id), notes)

    def load_plan(self, worker_id: str) -> dict[str, Any]:
        return self._load_worker_json(self.plan_path(worker_id))

    def save_plan(self, worker_id: str, plan: dict[str, Any]) -> None:
        self._save_worker_json(self.plan_path(worker_id), plan)

    @staticmethod
    def _load_worker_json(path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _save_worker_json(path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    def metrics(self) -> dict[str, Any]:
        """给服务端 /metrics 用的运行时快照（不是持久状态）。"""
        counts: dict[str, int] = {}
        for item in self.workers.values():
            counts[item.status] = counts.get(item.status, 0) + 1
        return {
            "workers": counts,
            "tokens": self.total_tokens,
            "cost_usd": round(self.total_cost_usd, 6),
            "elapsed": round(self._elapsed_before + (time.time() - self.started_at if self._run_active else 0), 1),
            "budget_tripped": self._budget_tripped,
        }
    # ------------------------------------------------------------------ 执行快照
    def _worker_state_path(self, worker_id: str) -> Path:
        return self.dir / "workers" / f"{worker_id}.jsonl"

    def _legacy_state_path(self, worker_id: str) -> Path:
        return self.dir / "workers" / f"{worker_id}.json"

    def _save_worker_state(
        self, worker: WorkerInstance, messages: list[dict], round_no: int, reported: bool
    ) -> None:
        """追加式快照：每轮只写"新增的消息"，不再整段重写（避免 O(n²) IO）。

        compact / restart 会让 messages 变小或换掉，此时写一条 `reset` 记录。
        """
        path = self._worker_state_path(worker.id)
        path.parent.mkdir(parents=True, exist_ok=True)
        offset = getattr(worker, "snapshot_offset", 0)
        if offset < 0 or offset > len(messages):
            record = {"op": "reset", "round": round_no, "reported": reported,
                      "messages": messages}
        else:
            record = {"op": "append", "round": round_no, "reported": reported,
                      "messages": messages[offset:]}
        record["execution"] = worker.execution_state()
        if not worker.tools_saved and worker.published_tools is not None:
            record["published_tools"] = worker.published_tools
        with path.open("ab+") as handle:
            append_jsonl_record(handle, record)
            if "published_tools" in record:
                worker.tools_saved = True
            if worker.input_seq > self._saved_input_seq.get(worker.id, 0):
                os.fsync(handle.fileno())
                self._saved_input_seq[worker.id] = worker.input_seq
        worker.snapshot_offset = len(messages)

    def load_worker_state(self, worker_id: str) -> dict[str, Any] | None:
        """重放追加式快照，重建 messages / round / reported。"""
        path = self._worker_state_path(worker_id)
        if path.is_file():
            messages: list[dict] = []
            round_no = 0
            reported = False
            execution: dict = {}
            published_tools = None
            with path.open("rb") as handle:
                for line in handle:
                    record = decode_jsonl_record(line)
                    if record is None:
                        continue
                    if record.get("op") == "reset":
                        messages = list(record.get("messages") or [])
                    else:
                        messages.extend(record.get("messages") or [])
                    round_no = int(record.get("round", round_no))
                    reported = bool(record.get("reported", reported))
                    execution = record.get("execution", execution)
                    if "published_tools" in record:
                        published_tools = record["published_tools"]
            return {"messages": messages, "round": round_no, "reported": reported,
                    "execution": execution, "published_tools": published_tools}

        legacy = self._legacy_state_path(worker_id)
        if legacy.is_file():
            try:
                return json.loads(legacy.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return None
        return None

    def live_snapshot(self) -> dict[str, Any]:
        """给前端的实时快照：worker / 当前工具 / 当前输出 / 上下文规模。"""
        events = self.log.read()
        view = project_worker_events(events)
        created: dict[str, float] = {}
        last_event: dict[str, dict[str, Any]] = {}
        last_assistant: dict[str, str] = {}
        for event in events:
            wid = event.get("worker_id")
            if not wid:
                continue
            if event.get("type") == "worker_created":
                created[wid] = float(event.get("ts") or 0)
            last_event[wid] = event
            if event.get("type") == "assistant_message":
                last_assistant[wid] = str(event.get("text") or "")

        now = time.time()
        workers: list[dict[str, Any]] = []
        with self._lock:
            current_workers = list(self.workers.values())
        for worker in current_workers:
            state = self.load_worker_state(worker.id) or {}
            messages = state.get("messages") or []
            chars = sum(map(_message_chars, messages))
            images = sum(
                1
                for item in messages
                if isinstance(item.get("content"), list)
                for part in item["content"]
                if isinstance(part, dict) and part.get("type") == "image_url"
            )
            tool = worker_tool_snapshot(view.workers.get(worker.id)) if worker.status == "running" else None
            output = self._live_outputs.get(worker.id) or last_assistant.get(worker.id, "")
            created_at = created.get(worker.id)
            completion = worker.budget.spent_completion_tokens
            generation = worker.generation_seconds
            if generation <= 0 and completion and created_at:
                generation = max(1.0, now - created_at)
            tps = round(completion / generation, 2) if generation > 0 else 0.0
            workers.append({
                "id": worker.id,
                "template": worker.template,
                "parent_id": worker.parent_id,
                "depth": worker.depth,
                "status": worker.status,
                "task": worker.task,
                "created_at": created.get(worker.id),
                "idle_seconds": round(now - self._beats.get(worker.id, now), 1),
                "round": int(state.get("round", 0) or 0),
                "context": {
                    "messages": len(messages),
                    "chars": chars,
                    "tokens_est": chars // 4,
                    "images": images,
                },
                "current_tool": tool,
                "waiting_tool": tool is not None,
                "tps": tps,
                "generation_seconds": round(generation, 2),
                "output": output[-4000:],
                "last_event": {
                    "type": (last_event.get(worker.id) or {}).get("type"),
                    "tool": (last_event.get(worker.id) or {}).get("tool"),
                    "ts": (last_event.get(worker.id) or {}).get("ts"),
                },
                "budget": worker.budget.snapshot(),
                "report": (
                    worker.report.to_dict() if worker.report else None
                ),
            })
        total_completion = sum(w["budget"].get("completion_tokens", 0) for w in workers)
        total_generation = sum(
            w["generation_seconds"] for w in workers if w["generation_seconds"] > 0
        )
        total_tps = round(total_completion / total_generation, 2) if total_generation else 0.0
        return {
            "run": {
                "now": now,
                "total_tps": total_tps,
                "deadline": self.run_deadline,
                "elapsed_seconds": (
                    round(self._elapsed_before + (now - self.started_at if self._run_active else 0), 1)
                    if self.run_deadline else None
                ),
                "total_tokens": self.total_tokens,
                "max_concurrent": self.scheduler.max_concurrent,
                "scheduler": self.scheduler.stats(),
            },
            "workers": workers,
        }
