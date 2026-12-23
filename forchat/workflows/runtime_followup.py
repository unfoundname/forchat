"""Same-instance delivery scheduling through the existing worker mailbox."""
from __future__ import annotations

import threading
from concurrent.futures import CancelledError, Future, TimeoutError
from contextlib import contextmanager
from copy import deepcopy

from ..primitives.check_receipt import scope_baseline
from ..primitives.runtime_tool_pipeline import nested_fields
from ..primitives.types import WorkerInstance
from ..primitives.worker_events import project_worker_events
from ..primitives.workspace import delivery_output_fields, worker_root
from .delivery.delivery_commands import pending_delivery_problem
from .delivery.workbench_revision import apply_workbench_revision
from .dispatch_acceptance import review_candidate_problem
from .dispatch_paths import assign_paths
from .followup_scope import plan_followup
from .integration import stale_integration_notice
from .report_guard import dispatch_count
from .review import delegated_pass_problem
from .runtime_host import WorkflowHost
from .slice_check_scope import rebind_requirement_checks
from .workflow_gates import file_write_operations


class FollowupMixin(WorkflowHost):
    def _requirement_owner(self, worker):
        parent = self.workers.get(worker.parent_id)
        if not parent or self.wf.workers[parent.template].dispatch_acceptance != "requirement":
            return None
        key = (worker.dispatch_preflight or {}).get("work_id")
        return f"owner:{key}" if key else f"owner:{parent.id}:{worker.template}"

    def replace_worker(self, worker_id: str, task: str | None = None, *, dedupe_key=None, by=None,
                       expected_delivery=None):
        """Do not admit two writers to the same requirement checkout."""
        with self._lock:
            old = self.workers.get(worker_id)
            if not old or (expected_delivery is not None and old.delivery != expected_delivery):
                return None
            owner = self._requirement_owner(old)
            if not owner:
                return self._replace_instance(worker_id, task, dedupe_key=dedupe_key, by=by)
            if (old.parent_id is None or self._spawn_keys.get(owner) != worker_id or old.id in self._followups
                    or old.status == "done" or self.workers[old.parent_id].status != "running"):
                return None
            number = old.delivery
            future = self._futures.get(old.id)
        if future is not None and not future.done():
            self.force_stop(worker_id)
            try:
                future.result(timeout=8)
            except CancelledError:
                pass
            except (RuntimeError, TimeoutError):
                return None
        with self._lock:
            if (old.parent_id is None or self._spawn_keys.get(owner) != worker_id or old.delivery != number or old.id in self._followups
                    or old.status not in ("killed", "failed", "interrupted")
                    or self.workers[old.parent_id].status != "running"):
                return None
            return self._replace_instance(worker_id, task, dedupe_key=owner, by=by)

    def _replace_instance(self, worker_id: str, task: str | None = None, *, dedupe_key=None, by=None) -> WorkerInstance | None:
        """宿主把跑偏/过长的 worker 停掉，用同一模板/范围换一个新任务重开（新实例）。"""
        old = self.workers.get(worker_id)
        if old is None:
            return None
        preflight = deepcopy(old.dispatch_preflight)
        if preflight is not None:
            preflight.pop("output_baseline", None)
            preflight.pop("output_baseline_delivery", None)
        transfer = self._requirement_owner(old)
        parent = self.workers.get(old.parent_id) if old.parent_id else None
        if transfer:
            dedupe_key = transfer
            adopted = [w.id for w in self.workers.values() if w.parent_id == old.id]
            preflight = {**(preflight or {}), "replaces": old.id, "adopted": adopted}
        if by and self.refresh_check_scope:
            preflight = {**(preflight or {}), **(self.refresh_check_scope(self, old, replacement=True) or {})}
        child = self._create_worker(
            old.template,
            task or old.task,
            parent=self.workers.get(old.parent_id) if old.parent_id else None,
            depth=old.depth,
            scope=old.scope or None,
            dedupe_key=dedupe_key,
            check_scope=deepcopy(old.check_scope),
            dispatch_preflight=preflight,
            inherited_messages=deepcopy(old.inherited_messages) if old.parent_id is not None else None,
            facts_owner=old.facts_owner or old.id,
        )
        if child is None:
            return None
        if transfer:
            self._spawn_keys[transfer] = child.id
            for wid in adopted:
                self.workers[wid].parent_id = child.id
            if adopted:
                self._dispatched_parents.add(child.id)
        self.log.append("worker_replaced", old=worker_id, new=child.id,
                        task=(task or old.task)[:120], **({"by": by} if by else {}))
        try:
            self._submit(child)              # 先排新实例，再停旧的，避免运行结束竞态
        except RuntimeError:
            child.status = "failed"
            return None
        if transfer and parent:
            self._queue_input(parent, f"{child.id} 已接替 {old.id} 的原任务和工作树。向新编号汇合并验收，原实例仅保留历史。")
        else:
            self.force_stop(worker_id)
        return child

    def _review_readiness(self, worker, template, reviewer):
        with self._lock:
            if dispatch_count(self, worker, template) < template.min_children:
                reason, problem = "missing_work", "先派发实际子需求，独验不能代替实现。"
            elif problem := pending_delivery_problem(self, worker):
                reason = "pending_delivery_commands"
            elif problem := stale_integration_notice(self, worker):
                reason = "integration_missing"
            elif not worker.check_scope or not worker.check_receipt or not worker.check_receipt.current():
                reason = "missing_parent_checks"
                next_call = "run_checks({})" if worker.check_scope else (
                    "run_checks(check_scope={checks:[...],candidate_files:[...]})，"
                    "用 name 或 covers 对应已冻结的非图像目标，candidate_files 逐个列出文件")
                problem = (f"整合检查通过后才能派发本轮独验。请你本人在当前合并目录执行 {next_call}。"
                           "bash 成功和子项回执都不能代替这一步。已有脚本直接复用，无需再派人复验。")
            else:
                view = project_worker_events(self.log.iter_events())
                problem = delegated_pass_problem(self, worker, view, exclude_template=reviewer)
                if not problem:
                    return ""
                reason = "unfinished_work"
            self.log.append("spawn_rejected", worker_id=worker.id, template=reviewer, reason=reason, detail=problem)
            return "错误：" + problem

    def _reuse_child(self, parent, template, child_template, task, key, preview, wait, args=None):
        with self._lock:
            child = next((w for w in reversed(list(self.workers.values()))
                          if w.parent_id == parent.id and w.template == child_template), None)
            if child is None:
                return None
            if child.status == "killed" and args is not None:
                if problem := self._review_retry_problem(parent, child, args):
                    return "错误：" + problem, None
                if preview:
                    return "预检通过：沿用原独验范围", child.id
                try:
                    child = self.replace_worker(child.id, task, dedupe_key=key, by=parent.id)
                except (OSError, RuntimeError, ValueError) as exc:
                    return "错误：" + str(exc), None
                if child is None:
                    return "错误：原独验范围未能重新排队。", None
                self._spawn_keys[key] = child.id
                result = f"原独验已按同一候选和冻结范围重新派发给 {child.id}。"
            elif child.status in ("killed", "interrupted"):
                return f"错误：原负责人 {child.id} 已停止或尚未恢复。", None
            elif preview:
                return "预检通过：沿用原负责人", child.id
            else:
                self.log.append("spawn_deduplicated", worker_id=parent.id, existing=child.id, key=key)
                result = f"职责已由 {child.id} 接单。"
                if child.status in ("done", "failed") and child.id not in self._followups:
                    result = self._tool_send_worker(parent, template, {
                        "worker_id": child.id, "after_delivery": child.delivery, "message": task})
                    if result.startswith("错误"):
                        return result, None
        if wait:
            result += "\n" + self._tool_wait_workers(parent, template, {"worker_ids": [child.id]})
        return result, child.id

    def _review_retry_problem(self, parent, child, args):
        role = self.wf.workers[child.template]
        denied = f"原负责人 {child.id} 的停止不能由本统筹恢复。"
        if (role.dispatch_acceptance != "review" or role.implementation_worktree or role.can_spawn or role.hooks
                or file_write_operations(role.tools, require_check_receipt=role.require_check_receipt)
                or {"git", "bash"}.intersection(role.tools)
                or not self._run_active or self._continuation_cancelled.is_set() or child.id in self._hard_workers):
            return denied
        future = self._futures.get(child.id)
        if child.id in self._executions or child.id in self._followups or (future is not None and not future.done()):
            return f"原独验 {child.id} 正在退出，等待结束后再重试。"
        if not self._parent_stopped_review(parent, child):
            return denied
        binding = child.dispatch_preflight or {}
        scope = child.check_scope
        root = worker_root(child, self.workspace)
        if not scope or not binding.get("review_candidate") or review_candidate_problem(child, root):
            return "原独验的候选文件已变化，不能复用原范围。"
        if not binding.get("check_scope_baseline") or scope_baseline(root, scope) != binding["check_scope_baseline"]:
            return "原独验的冻结基准已变化，不能复用原范围。"
        try:
            submitted = assign_paths(args, None, parent, root, role, "")
            reads = submitted.get("required_reads", [])
            approved_reads = assign_paths({"required_reads": list(binding.get("reading_packet", {}))},
                                          None, parent, root, role, "")["required_reads"] if reads else []
        except ValueError as exc:
            return str(exc)
        if (submitted.get("check_scope", scope) != scope
                or submitted.get("acceptance_cases", binding["acceptance_cases"]) != binding["acceptance_cases"]
                or submitted.get("paths", child.scope) != child.scope
                or not isinstance(reads, list)
                or any(not isinstance(path, str) or path not in approved_reads for path in reads)
                or set(submitted) - {"template", "task", "dedupe_key", "wait", "check_scope", "acceptance_cases",
                                     "paths", "required_reads"}):
            return "停止后的重派沿用原独验，省略 check_scope、acceptance_cases 和路径授权。"
        return ""

    def _parent_stopped_review(self, parent, child):
        actor = None
        host_stopped = stopped = False
        delivery = 0
        for event in self.log.iter_events():
            if event["type"] == "stop_all_requested" and delivery == child.delivery and not stopped:
                host_stopped = True
            if event.get("worker_id") != child.id:
                continue
            kind = event["type"]
            if kind in ("worker_created", "worker_started", "worker_resumed", "worker_followup_started"):
                delivery = event.get("delivery", delivery or 1)
            if delivery != child.delivery or event.get("delivery", delivery) != delivery:
                continue
            if kind in ("worker_force_stopped", "worker_hard_killed", "worker_killed_on_shutdown"):
                host_stopped = True
            elif kind == "worker_stop_requested" and "by" in event:
                actor = event["by"]
            elif kind == "worker_done":
                stopped = event.get("status") == "killed" and event.get("reason") == "stopped"
        return stopped and not host_stopped and actor == parent.id

    @contextmanager
    def _worker_execution(self, worker):
        """Own the whole delivery, including final reports and synchronous hooks."""
        owner = threading.get_ident()
        with self._lock:
            previous = self._executions.get(worker.id)
            nested = previous == owner
            if previous is not None and not nested:
                raise RuntimeError(f"worker {worker.id} already has an execution")
            if not nested:
                self._executions[worker.id] = owner
        try:
            yield
        finally:
            if not nested:
                try:
                    self._continue_deliveries(worker)
                finally:
                    with self._lock:
                        if self._executions.get(worker.id) == owner:
                            self._executions.pop(worker.id, None)

    def _continue_deliveries(self, worker):
        """Keep an already admitted execution slot until its queued deliveries drain."""
        while True:
            with self._lock:
                reservation = self._followups.get(worker.id)
                if reservation is None and self._mailbox_size(worker.id):
                    self._reserve_unread_messages(worker)
                    reservation = self._followups.get(worker.id)
                if reservation is None:
                    self._executions.pop(worker.id, None)
                    return
                completion = reservation["future"]
            try:
                state = self._prepare_followup(worker, completion)
                if state is None:
                    continue
                if not completion.set_running_or_notify_cancel():
                    with self._lock:
                        self._cancel_followup(worker, completion, "cancelled")
                    continue
                self._run_child_worker(worker, state)
            except Exception as exc:
                with self._lock:
                    self._cancel_followup(worker, completion, f"{type(exc).__name__}: {exc}")
            else:
                if not completion.done():
                    completion.set_result(None)

    def _reserve_unread_messages(self, worker):
        messages = self._drain_mailbox(worker.id)
        accepted = [item for item in messages if item.get("kind") != "progress"
                    and not self._followup_problem(worker, item.get("sender"))]
        for item in messages:
            if item not in accepted:
                self.log.append("worker_message_undelivered", worker_id=worker.id,
                                sender=item.get("sender"), reason="delivery ended")
        if not accepted:
            return
        completion: Future = Future()
        self._followups[worker.id] = {"future": completion, "sender": accepted[0]["sender"],
                                     "task": accepted[0]["text"], "delivery": worker.delivery + 1}
        self._futures[worker.id] = completion
        for item in accepted:
            self._mailbox(worker.id).put(item)
            self.log.append("worker_followup_requested", worker_id=worker.id,
                            sender=item["sender"], message=item["text"], delivery=worker.delivery + 1,
                            input_seq=item.get("input_seq"))

    def _followup_problem(self, worker, sender):
        if (key := self._requirement_owner(worker)) and self._spawn_keys.get(key, worker.id) != worker.id:
            return "requirement has been transferred to its replacement"
        if not self._run_active or self._deadline_exceeded() or self._hard_stopped or self._budget_tripped:
            return "run is not accepting follow-ups"
        roots = [item for item in self.workers.values() if item.parent_id is None]
        if self._continuation_cancelled.is_set() or any(
            self._stop_events.get(item.id, threading.Event()).is_set() for item in roots
        ):
            return "run is stopping"
        if worker.parent_id is None or (worker.status not in ("done", "failed") and worker.report is None):
            return "only completed children can be continued"
        stop = self._stop_events.get(worker.id)
        if worker.status in ("killed", "interrupted") or stop is not None and stop.is_set():
            return "worker was stopped"
        if not self._is_control_sender(worker, sender):
            return "only the parent, ancestor root or host can continue this worker"
        tpl = self.wf.workers.get(worker.template)
        if tpl is None or worker.depth > self.max_depth:
            return "worker template or depth is no longer allowed"
        if tpl.dispatch_acceptance == "review" and (parent := self.workers.get(worker.parent_id)):
            if problem := stale_integration_notice(self, parent):
                return problem
        hard = self._hard_worker_limit(tpl)
        if (worker.id in self._hard_workers
                or hard and worker.budget.spent_tokens >= hard
                or self.max_total_hard_tokens and self.total_tokens >= self.max_total_hard_tokens):
            return "hard token budget exhausted"
        if worker.budget.wall_seconds > 0 and worker.budget.spent_seconds >= worker.budget.wall_seconds:
            return "worker wall-clock budget exhausted"
        active = self._active_worker_count(exclude=worker.id)
        if active >= self.max_workers:
            return "active worker limit reached"
        return None

    def post_message(self, worker_id: str, text: str, sender: str = "host", *,
                     after_delivery: int | None = None, command_plan=None, check_revision=None,
                     progress_only=False, acceptance_cases=None) -> bool:
        launch = None
        with self._lock:
            worker = self.workers.get(worker_id)
            if worker is None or worker.status in ("killed", "interrupted"):
                return False
            if command_plan is not None and after_delivery is None:
                return False
            reservation = self._followups.get(worker_id)
            if progress_only and (
                worker.status != "running" or worker.report is not None or reservation is not None
                or any(v is not None for v in (after_delivery, check_revision, command_plan, acceptance_cases))
                or not (source := self.workers.get(sender))
                or (source.parent_id != worker_id and worker.parent_id != source.id)
            ):
                return False
            requirement = check_revision is not None and self.wf.workers[worker.template].dispatch_acceptance == "requirement"
            if check_revision is not None and (
                after_delivery is None or sender != worker.parent_id or not (requirement or self.refresh_check_scope)
                or worker.status not in ("done", "failed") or worker_id in self._executions
            ):
                raise ValueError("仅直属父 Worker 可按最新交付轮次重绑已结束实例的检查基准")
            if after_delivery is not None and (
                type(after_delivery) is not int or after_delivery < 1
                or worker.delivery != after_delivery or worker.report is None or reservation is not None
            ):
                return False
            if reservation and acceptance_cases is not None:
                raise ValueError("已有追加派工待启动，不能在同一交付中改变验收范围")
            followup_scope = None if reservation else plan_followup(self, worker, sender, acceptance_cases, text)
            if reservation is not None:
                if self._followup_problem(worker, sender):
                    return False
            elif worker.status in ("done", "failed") or worker.report is not None:
                problem = self._followup_problem(worker, sender)
                if problem:
                    self.log.append("worker_followup_rejected", worker_id=worker_id,
                                    sender=sender, reason=problem)
                    return False
                execution = self._executions.get(worker_id)
                if execution is None and self.load_worker_state(worker_id) is None:
                    return False
                if requirement:
                    rebind_requirement_checks(self, worker, check_revision)
                elif check_revision is not None:
                    if self.refresh_check_scope is None:
                        return False
                    self.refresh_check_scope(self, worker, rebind_from=(self.workers[sender], check_revision))
                completion: Future = Future()
                reservation = {"future": completion, "sender": sender, "task": text, "delivery": worker.delivery + 1}
                if command_plan is not None:
                    reservation["command_plan"] = command_plan
                self._followups[worker_id] = reservation
                self._futures[worker_id] = completion
                launch = completion if execution is None else None
            item = self._queue_input(worker, text, sender=sender, command_plan=command_plan, followup_scope=followup_scope,
                                     kind="progress" if progress_only else "message")
            if reservation is not None:
                self.log.append("worker_followup_requested", worker_id=worker_id,
                                sender=sender, message=text, delivery=reservation["delivery"],
                                input_seq=item["input_seq"], **({"scope": followup_scope} if followup_scope else {}),
                                **nested_fields(self.workers.get(sender)))
        if launch is not None:
            self._dispatch_followup(worker, launch)
        return True

    def _dispatch_followup(self, worker, completion):
        try:
            state = self._prepare_followup(worker, completion)
            if state is not None:
                self._submit(worker, resume=state, completion=completion)
        except Exception as exc:
            with self._lock:
                self._cancel_followup(worker, completion, f"{type(exc).__name__}: {exc}")

    def _cancel_followup(self, worker, completion, reason):
        reservation = self._followups.pop(worker.id, None)
        self._mailbox(worker.id).drain()
        stop = self._stop_events.get(worker.id)
        stopped = (completion.cancelled() or not self._run_active or self._deadline_exceeded()
                   or worker.status == "killed" or stop is not None and stop.is_set())
        worker.status = "killed" if stopped else "interrupted"
        worker.report = None
        delivery = reservation["delivery"] if reservation is not None else worker.delivery
        self.log.append("worker_followup_cancelled", worker_id=worker.id, delivery=delivery,
                        status=worker.status, reason=reason)
        promises = {completion}
        if reservation is not None:
            promises.add(reservation["future"])
        for promise in promises:
            if not promise.done():
                promise.set_result(None)

    def _prepare_followup(self, worker, completion):
        with self._lock:
            reservation = self._followups.get(worker.id)
            if reservation is None or reservation["future"] is not completion:
                return
            problem = self._followup_problem(worker, reservation["sender"])
            if problem or completion.cancelled():
                self._cancel_followup(worker, completion, problem or "cancelled")
                return
            state = self.load_worker_state(worker.id)
            if not state or not state.get("messages"):
                self._cancel_followup(worker, completion, "worker snapshot unavailable")
                return
            if update := reservation.get("command_plan"):
                changed = apply_workbench_revision(worker, update)
                self.log.append("workbench_plan_rebound", worker_id=worker.id, delivery=reservation["delivery"],
                                source_commit=update["acceptance_commit"], invalidated_stages=changed)
            state = self._prepare_resume(worker, new_delivery=True, new_task=reservation.get("task"))
            self._followups.pop(worker.id, None)
            worker.status = "queued"
            self.log.append("worker_followup_started", worker_id=worker.id, delivery=worker.delivery,
                            task=worker.task, **delivery_output_fields(worker))
        return state
