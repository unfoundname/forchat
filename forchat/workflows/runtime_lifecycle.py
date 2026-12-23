"""Run lifecycle shared by fresh execution and same-instance continuation."""
from __future__ import annotations

import math
import threading
import time
from contextlib import contextmanager, nullcontext

from ..check_evidence import candidate_fingerprints
from ..primitives import hooks as hooks_mod
from ..primitives import runtime_resources
from ..primitives.check_receipt import effective_check_scope
from ..primitives.hooks import HookContext
from ..primitives.repair_progress import stalled_repair_report
from ..primitives.retry_policy import continue_delivery, restart_worker
from ..primitives.runtime_launch import claim_unstarted_child, first_turn_recovery
from ..primitives.runtime_recovery import journal_revision, refresh_durable_state
from ..primitives.scheduler import Scheduler
from ..primitives.schema import text
from ..primitives.store import EventLog
from ..primitives.types import Report, Status, WorkerInstance
from ..primitives.workspace import delivery_output_fields, worker_root
from .delivery.delivery_commands import delivery_plan
from .delivery.delivery_records import reconcile_delivery_record
from .report_guard import preserved_report
from .runtime_host import WorkflowHost
from .runtime_updates import append_resume_updates, pending_context
from .self_repair import last_repair_report
from .slice_check_scope import refresh_review_baseline


def resume_options(*, additional_tokens=0, wall_seconds=None, until_complete=False, round_limits=None):
    if type(additional_tokens) is not int or additional_tokens < 0:
        raise ValueError("additional_tokens must be a nonnegative integer")
    if wall_seconds is not None and (
        type(wall_seconds) not in (int, float) or not math.isfinite(wall_seconds) or wall_seconds <= 0
    ):
        raise ValueError("wall_seconds must be a positive finite number")
    if type(until_complete) is not bool:
        raise ValueError("until_complete must be a boolean")
    if round_limits is not None and (not isinstance(round_limits, dict) or any(
        not isinstance(key, str) or not key.strip() or type(value) is not int or value < 1
        for key, value in round_limits.items()
    )):
        raise ValueError("round_limits must map worker template names to positive integers")
    options = dict(additional_tokens=additional_tokens, wall_seconds=wall_seconds,
                   until_complete=until_complete)
    if round_limits:
        options["round_limits"] = dict(round_limits)
    return options


class LifecycleMixin(WorkflowHost):
    _root_id: str | None
    _restore_revision: list[tuple] | None
    _recovering_children: tuple[WorkerInstance, ...]
    _total_budget_logged: bool
    _run_active: bool
    scheduler: Scheduler
    run_deadline: float | None
    max_wall_seconds: float
    soft_wall_seconds: float

    def round_limit(self, template):
        return self._round_limits.get(template.name, template.max_rounds)

    def validate_round_limits(self, limits):
        for name, value in limits.items():
            if name not in self.wf.workers:
                raise ValueError(f"unknown worker template in round_limits: {name}")
            current = self.round_limit(self.wf.workers[name])
            if current is None or value < current:
                raise ValueError(f"round_limits can only extend the current window: {name}")

    def validate_continuation_budget(self, root, options):
        hard_worker = self._hard_worker_limit(self.wf.workers[root.template])
        if ((self.max_total_hard_tokens and self.total_tokens >= self.max_total_hard_tokens)
                or (hard_worker and root.budget.spent_tokens >= hard_worker)):
            raise ValueError("hard token budget exhausted; continuation cannot bypass the limit")
        if root.budget.wall_seconds > 0 and root.budget.spent_seconds >= root.budget.wall_seconds:
            raise ValueError("root worker wall-clock budget exhausted")
        if (self.max_total_tokens and options["until_complete"]
                and self.total_tokens >= self.max_total_tokens + options["additional_tokens"]):
            raise ValueError("continuation needs an explicit additional token grant")

    def reserve_execution(self):
        """Reserve the run before an asynchronous continuation is acknowledged."""
        reservation = self.log.execution_lock()
        reservation.__enter__()
        self._execution_reservation = reservation
        try:
            refresh_durable_state(self)
        except BaseException:
            self.release_execution_reservation()
            raise

    def release_execution_reservation(self):
        reservation, self._execution_reservation = self._execution_reservation, None
        if reservation is not None:
            reservation.__exit__(None, None, None)

    def force_stop(self, worker_id: str, *, expected_delivery=None) -> bool:
        """Persist the host's stop before cancelling the current or reserved delivery."""
        with self._lock:
            worker = self.workers.get(worker_id)
            followup = self._followups.get(worker_id)
            if worker is None or worker.status in ("done", "failed", "killed", "interrupted") and followup is None:
                return False
            delivery = followup["delivery"] if followup is not None else worker.delivery
            if expected_delivery is not None and delivery != expected_delivery:
                return False
            self.log.append("worker_force_stopped", worker_id=worker_id, delivery=delivery)
            self._request_stop(worker_id)
            future = self._futures.get(worker_id)
        if self.cancel_processes is not None:
            self.cancel_processes(worker_id)
        if future is not None:
            future.cancel()
        return True

    @contextmanager
    def _execution_scope(self):
        reservation, self._execution_reservation = self._execution_reservation, None
        if reservation is None:
            with self.log.execution_lock():
                yield
        else:
            try:
                yield
            finally:
                reservation.__exit__(None, None, None)

    def start(self, task, template=None, *, initial_messages=()):
        text(task, "task")
        with self._execution_scope():
            refresh_durable_state(self)
            return self._start_phase(task, template, initial_messages)

    def _start_phase(self, task, template=None, initial_messages=()):
        self.run_deadline = time.time() + self.max_wall_seconds
        root = self._create_worker(template or self.wf.entry, task, parent=None, depth=0,
                                   inherited_messages=[dict(item) for item in initial_messages])
        if root is None:
            self.log.append("run_finished", status="failed", workers=0, total_tokens=0,
                            elapsed=0, reason="root_worker_unavailable")
            raise RuntimeError("根 worker 创建失败，检查 workflow 配置")
        self._root_id = root.id
        self.root_ready.set()
        return self._execute_phase(root)

    def has_resume_inputs(self, worker):
        return (worker.id in self._unstarted_workers or first_turn_recovery(self, worker) is not None
                or bool((self.load_worker_state(worker.id) or {}).get("messages")))

    def auto_resume(self, task=None, *, additional_tokens=0, wall_seconds=None, until_complete=False,
                    round_limits=None):
        options = resume_options(additional_tokens=additional_tokens, wall_seconds=wall_seconds,
                                 until_complete=until_complete, round_limits=round_limits)
        if task is not None:
            text(task, "task")
        if self._run_active:
            raise RuntimeError("run already executing")
        reserved = self._execution_reservation is not None
        with self._execution_scope():
            if not reserved:
                refresh_durable_state(self)
            self._validate_service_bindings()
            self.validate_round_limits(options.get("round_limits", {}))
            root = self.workers.get(self._root_id) if self._root_id else None
            if root is None:
                return self._start_phase(task or "继续原任务")
            if root.status == "killed":
                raise ValueError("根 worker 已被明确停止，不能自动恢复")
            if not self.has_resume_inputs(root):
                raise ValueError(f"没有 {root.id} 的执行快照")
            deadline = time.time() + (wall_seconds or self.max_wall_seconds)
            while True:
                self.validate_continuation_budget(root, options)
                self._open_continuation(root, deadline, **options)
                # A grant belongs to this explicit resume request, not each repair round.
                options["additional_tokens"] = 0
                interrupted = [item for item in self.workers.values()
                               if item.id != root.id and item.status == "interrupted"]
                self.log.append("auto_resume", resumed=[w.id for w in interrupted],
                                root=root.id, interrupted=len(self.interrupted))
                state = self._prepare_resume(root, message=task, new_delivery=root.status != "interrupted")
                result = self._execute_phase(root, state, interrupted)
                endings = self.log.query(type="worker_done", worker_id=root.id)
                terminal_reason = endings[-1].get("reason") if endings else None
                if not continue_delivery(
                    enabled=until_complete, reason=terminal_reason, expired=time.time() >= deadline,
                    passed=result.status == "done" and result.report and result.report.verdict == "PASS",
                    stopped=(result.status == "killed" or self._hard_stopped or root.id in self._hard_workers
                             or self._continuation_cancelled.is_set()),
                ):
                    return result
                # Continue the original decision-maker; never create a replacement tree.
                task = ("上一阶段尚未完成全部验收。保留原成果，先阅读自己的 plan、笔记和原 worker 报告，"
                        "向原负责人续派未完成项；修复并复验，全部满足原要求才 report PASS。")

    def _open_continuation(self, root, deadline, *, additional_tokens, wall_seconds, until_complete,
                           round_limits=None):
        self.scheduler.shutdown()
        self.scheduler = Scheduler(self.scheduler.max_concurrent, self.worker_limiter)
        self.log.close()
        self.log: EventLog = EventLog(self.dir)
        self._futures.clear()
        self._followups.clear()
        self._executions.clear()
        self._stop_events.clear()
        self._init_pause()
        self._round_limits.update(round_limits or {})
        if self.max_total_tokens:
            self.max_total_tokens += additional_tokens
        self._budget_tripped = self._soft_budget_exhausted()
        self._total_budget_logged = False
        self.max_wall_seconds = wall_seconds or self.max_wall_seconds
        self.soft_wall_seconds = min(self.soft_wall_seconds, self.max_wall_seconds)
        self.started_at = time.time()
        self.run_deadline = deadline
        self.log.append("run_resumed", root=root.id, workers=len(self.workers),
                        next_seq=self._seq + 1, interrupted=len(self.interrupted),
                        additional_tokens=additional_tokens, token_limit=self.max_total_tokens,
                        wall_seconds=self.max_wall_seconds, elapsed_before=self._elapsed_before,
                        until_complete=until_complete, round_limits=dict(self._round_limits))

    def _prepare_resume(self, worker, *, message=None, new_delivery=False, new_task=None):
        self._validate_service_bindings(worker)
        state = self.load_worker_state(worker.id)
        recovery = first_turn_recovery(self, worker)
        if not state or not state.get("messages"):
            if recovery is None:
                raise ValueError(f"没有 {worker.id} 的执行快照")
            state = {"messages": [*self._initial_messages(worker, self.wf.workers[worker.template]), recovery.note()],
                     "launch_recovery": True}
        worker.snapshot_offset = len(state["messages"])
        restored = self._restored_notes(worker)
        worker.report = None
        worker.checks_passed = worker.hygiene_passed = None
        worker.check_receipt = None
        worker.workspace_check = None
        worker.restart_requested = False
        worker.retries_used = 0
        if new_delivery:
            worker.delivery += 1
            preflight = worker.dispatch_preflight or {}
            if "review_candidate" in preflight:
                refresh_review_baseline(self, worker)
                preflight = worker.dispatch_preflight
                preflight["review_candidate"] = candidate_fingerprints(
                    worker_root(worker, self.workspace),
                    effective_check_scope(worker, self.wf.workers[worker.template])["candidate_files"],
                )
                self.log.append("review_candidate_bound", worker_id=worker.id, delivery=worker.delivery,
                                files=preflight["review_candidate"])
            worker.artifacts = []
            worker.report_draft = {}
            worker.pending_repair = {}
            worker.written_paths = []
            worker.repair_progress = {}
        if new_task:
            worker.task = new_task
            worker.last_instruction = ""
        self._stop_events[worker.id] = threading.Event()
        self._beats[worker.id] = time.time()
        self._suspect_workers.discard(worker.id)
        self._stuck_reported.discard(worker.id)
        state.update(reported=False, round=0)
        for note in restored:
            if note not in state["messages"]:
                state["messages"].append(note)
        append_resume_updates(worker, state)
        if not new_delivery and self.wf.workers[worker.template].coordination_only:
            notices = [reconcile_delivery_record(self, worker), delivery_plan(self, worker).pending,
                       pending_context(self, worker)]
            if note := "\n".join(filter(None, notices)):
                state["messages"].append({"role": "user", "content": note})
        if message:
            self._queue_input(worker, message, kind="resume")
        self._inject_mailbox(worker, state["messages"])
        # Ordinary follow-ups carry the assignment in the queued parent message.
        if new_task and not message and new_task != worker.last_instruction:
            state["messages"].append({"role": "user", "content": "本次交付任务：\n" + new_task})
        # Keep launch recovery repeatable if the process dies before its first complete round.
        if not state.get("launch_recovery"):
            self._save_worker_state(worker, state["messages"], 0, False)
        worker.status = "queued"
        self.log.append("worker_resumed", worker_id=worker.id, delivery=worker.delivery,
                        round=0, new_delivery=new_delivery, task=worker.task)
        return state

    def resume_worker(self, worker_id, *, task=None):
        worker = self.workers.get(worker_id)
        if worker is None:
            raise KeyError(f"这个 run 里没有 worker {worker_id}")
        if not self.has_resume_inputs(worker):
            raise KeyError(f"没有 {worker_id} 的执行快照")
        if task is None and worker_id == self._root_id and not self._run_active:
            return self.auto_resume()
        if worker.id in self._executions:
            raise RuntimeError("worker already executing")
        active = self._run_active
        with nullcontext() if active else self._execution_scope():
            if not active:
                observed = (worker.delivery, worker.status, worker_id in self._unstarted_workers)
                refresh_durable_state(self)
                worker = self.workers.get(worker_id)
                if worker is None or observed != (worker.delivery, worker.status, worker_id in self._unstarted_workers):
                    raise KeyError(f"{worker_id} 的交付状态已变化，请重新查看运行记录")
            state = None if claim_unstarted_child(self, worker) else self._prepare_resume(
                worker, new_delivery=worker.status != "interrupted", message=task, new_task=task)
            if not active or self.run_deadline is None:
                self.run_deadline = time.time() + self.max_wall_seconds
            self._run_active = True
            if not active:
                self._open_previews()
            try:
                if worker.parent_id is None:
                    self._run_worker(worker, resume=state, run_hooks=False)
                else:
                    self._run_child_worker(worker, resume=state)
            finally:
                self._run_active = active
                if not active:
                    self._close_execution()
        return worker

    def _submit_recovered_children(self):
        recovering, self._recovering_children = self._recovering_children, ()
        for item in sorted(recovering, key=lambda item: -item.depth):
            if item.id in self._unstarted_workers:
                self._submit(item)
                self._unstarted_workers.discard(item.id)
            elif self.load_worker_state(item.id):
                self._submit(item, resume=self._prepare_resume(item))

    def _open_previews(self):
        from ..run_previews import RunPreviews
        self.previews = RunPreviews(self.log)

    def _close_execution(self):
        try:
            self.scheduler.shutdown()
        finally:
            self.previews.close()

    def _execute_phase(self, root, resume=None, interrupted=()):
        self._open_previews()
        self._run_active = True
        self._recovering_children = tuple(interrupted)
        watchdog = self._start_watchdog()
        status = "done"
        try:
            self._run_worker(root, resume=resume, run_hooks=resume is None or bool(resume.get("launch_recovery")))
        except BaseException:
            status = "aborted"
            raise
        finally:
            self._recovering_children = ()
            self._run_active = False
            watchdog.set()
            if self._deadline_exceeded() or self._hard_stopped:
                self._cancel_queued_workers()
            self._close_execution()
            for leftover in self.workers.values():
                if leftover.status in ("queued", "running"):
                    leftover.status = "killed"
                    if leftover.report is None:
                        leftover.report = Report(worker_id=leftover.id, status="failed",
                                                 summary="（运行结束：worker 未完成）")
                    self.log.append("worker_killed_on_shutdown", worker_id=leftover.id, delivery=leftover.delivery)
            if status == "done":
                status = "done" if root.status == "done" else (
                    "killed" if root.status == "killed" else "failed")
            phase_elapsed = time.time() - self.started_at
            self._elapsed_before += phase_elapsed
            completion = {}
            if self.before_finish is not None:
                try:
                    completion["candidate_sha256"] = self.before_finish(self)
                except (OSError, RuntimeError, ValueError) as exc:
                    status = "failed"
                    completion["candidate_error"] = str(exc)
            self.log.append("run_finished", status=status, workers=len(self.workers),
                            total_tokens=self.total_tokens, budget_exceeded=self._budget_tripped or any(
                                w.budget.soft_logged for w in self.workers.values()),
                            budget_limit=self.max_total_tokens, budget_hard_stops=self.hard_stop_count,
                            contract_violations=self.contract_violation_count,
                            **({"total_cost_usd": round(self.total_cost_usd, 6)} if self.pricing else {}),
                            scheduler=self.scheduler.stats(), elapsed=round(self._elapsed_before, 3), **completion,
                            phase_elapsed=round(phase_elapsed, 3), counters_cumulative=True)
            self.log.close()
            self._restore_revision = journal_revision(self)
        return root

    def _finish(self, worker: WorkerInstance, reason: str, reported: bool, last_text: str = "") -> None:
        tpl = self.wf.workers[worker.template]
        if reason == "wall_clock":
            if self._deadline_exceeded():
                self.log.append("run_expired", worker_id=worker.id, limit=self.max_wall_seconds)
            else:
                self.log.append("worker_wall_exceeded", worker_id=worker.id, limit=worker.budget.wall_seconds,
                                spent=round(worker.budget.spent_seconds, 1))
        if restart_worker(reason, worker.retries_used, tpl.retries):
            worker.retries_used += 1
            worker.report = None
            self.log.append("worker_retry", worker_id=worker.id,
                            attempt=worker.retries_used, retries=tpl.retries)
            self._run_worker(worker, resume=self.load_worker_state(worker.id), run_hooks=False)
            return

        if worker.report is None:
            worker.report = (preserved_report(self, worker) or stalled_repair_report(worker) or last_repair_report(worker)
                             or self._fallback_report(worker, last_text))
            if not worker.report.summary or worker.report.summary == "（无输出，未调用 report）":
                worker.report.summary = f"未调用 report（reason={reason}）"
            worker.report.unresolved.append(f"worker 结束原因：{reason}")
        if reason in ("partial_stream", "report_stalled"):
            worker.report.verdict = "FAIL"
        status: Status
        if reason == "stopped":
            status = "killed"
        elif reported and getattr(worker.report, "verdict", "PASS") == "PASS":
            status = "done"
        else:
            status = "failed"
        # report 只代表交付结束；只有 verdict=PASS 才算完成。
        worker.report.status = "done" if status == "done" else "failed"
        runtime_resources.account_report(self, worker)
        worker.status = status
        self.log.append(
            "worker_done",
            worker_id=worker.id,
            status=worker.status,
            delivery=worker.delivery,
            reason=reason,
            reported=reported,
            budget=worker.report.budget,
            **({"review_commit":worker.report.review_commit} if worker.report.review_commit else {}),
        )
        self.log.append("report", worker_id=worker.id, delivery=worker.delivery,
                        task=worker.task, input_seq=worker.input_seq, report=worker.report.to_dict(),
                        **delivery_output_fields(worker))
        if not reported and status == "failed":
            self._notify_interrupted_owner(worker, reason)
        if worker.id == self._root_id and reason == "wall_clock":
            # Scheduler.shutdown joins live executions. Signal children before
            # joining them without treating a deadline as a user cancellation.
            self._request_active_stops()
            return
        self._run_hooks(worker, "on_done" if worker.status == "done" else "on_fail")

    def _run_hooks(self, worker: WorkerInstance, when: str) -> None:
        tpl = self.wf.workers[worker.template]
        for entry in tpl.hooks.get(when, []):
            if hooks_mod.is_spawn(entry):
                template = entry["spawn"]
                task = str(entry.get("task", "review {worker_id}")).format(
                    worker_id=worker.id, template=tpl.name
                )
                child = self._create_worker(template, task, parent=worker, depth=worker.depth)
                if child is None:
                    continue
                self.log.append("hook_spawn", worker_id=worker.id, hook=when,
                                child=child.id, template=template)
                if entry.get("wait", False):
                    self._run_child_worker(child)
                else:
                    self._submit(child)
                continue

            action = hooks_mod.ACTION_HOOKS[entry["action"]]
            ctx = HookContext(runtime=self, worker_id=worker.id, state=self.state)
            if entry.get("sync", True):
                result = action(ctx)
                self.log.append("hook_action", worker_id=worker.id, hook=when,
                                action=entry["action"], result=result)
            else:
                self.scheduler.submit(self._hook_async, worker.id, when, action, ctx)

    def _hook_async(self, worker_id: str, when: str, action, ctx: HookContext) -> None:
        result = action(ctx)
        self.log.append("hook_action", worker_id=worker_id, hook=when, action=action.__name__,
                        result=result, async_=True)
