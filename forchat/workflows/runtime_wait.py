"""Wait for current deliveries, optionally collecting their receipts and commits."""
from __future__ import annotations

import contextlib
import json
import sys
import time

from ..primitives.check_receipt import wait_receipt_lines
from ..primitives.report_read import PROPOSED_ENTRY, handoff_limitations, normalize_wait_targets
from ..primitives.runtime_tool_pipeline import current_jobs
from ..primitives.types import WorkerInstance
from ..text import clip_text
from ..tool_output import ToolOutput
from .candidate_verification import verification_run
from .definition import WorkerTemplate
from .delivery.delivery_commands import available_commands, delivery_plan
from .dispatch_commits import CommitWatch
from .dispatch_plan import pending_assignment_notice
from .integration import integration_context
from .integration_precheck import pending_product_checks
from .merge_checks import check_ready, has_early_check
from .requirement_recheck import recheck_targets
from .runtime_host import WorkflowHost
from .slice_merge import collect_slices, merge_request_problem
from .workflow_gates import can_dispatch_commit, deferred_acceptance, development_checks


class WaitMixin(WorkflowHost):
    @contextlib.contextmanager
    def _join(self, worker, pending, until):
        """A waiter on any can progress if even one target can still finish."""
        with self._lock:
            self._active_joins[worker.id] = (until, frozenset(pending))
            blocked = set(self._active_joins)
            while worker.id in blocked:
                remaining = set()
                for wid in blocked:
                    mode, targets = self._active_joins[wid]
                    if (targets <= blocked if mode == "any" else not targets.isdisjoint(blocked)):
                        remaining.add(wid)
                if remaining == blocked:
                    break
                blocked = remaining
            if worker.id in blocked:
                del self._active_joins[worker.id]
        if worker.id in blocked:
            yield ("错误：继续等待会形成循环等待，涉及 " + "、".join(sorted(blocked)) +
                   "。先用现有契约和夹具继续，若必须依赖真实代码，请通知共同上级按中间提交协调。"
                   "本次没有合并或签收。")
            return
        try:
            with self._waiting_for_children(worker):
                yield None
        finally:
            with self._lock:
                self._active_joins.pop(worker.id, None)

    def _tool_wait_workers(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        if problem := merge_request_problem(self, worker, tpl, args):
            return "错误：" + problem
        merge = args.get("merge", False)
        ids = [str(i) for i in args.get("worker_ids") or []]
        until = args.get("until", "all")
        watch = None
        deferred = deferred_acceptance(self.wf)
        if until == "commit" and deferred and can_dispatch_commit(tpl):
            until = "any"
            watch = CommitWatch(self, worker)
        include_receipts = args.get("include_receipts") is True
        if until not in ("all", "any"):
            return "错误：wait_workers.until 必须是 all 或 any"
        timeout = args.get("timeout_seconds", 120)
        if type(timeout) not in (float, int) or not 0 < timeout <= sys.float_info.max:
            return "错误：wait_workers.timeout_seconds 必须是有限的正数"
        jobs=current_jobs(worker)
        deadline = (float("inf") if deferred and "timeout_seconds" not in args
                    else time.monotonic() + timeout)
        if "job_ids" in args or "cancel" in args:
            return jobs.wait(args,deadline,until) if jobs else "错误：本轮没有后台命令。"
        with self._lock:
            if not ids:
                ids = [wid for wid, w in self.workers.items()
                       if w.parent_id == worker.id and (merge or include_receipts or wid in self._futures)]
            else:
                ids = normalize_wait_targets(self.workers, ids, worker.id)
            futures = {wid: self._futures[wid] for wid in ids if wid in self._futures}
            pending = {wid: future for wid, future in futures.items() if not future.done()}
            initial_pending = len(pending)
            # On re-entry a signed consumer still waiting for its producer
            # must not spin until=any on the same completed future.
            ready_to_continue = until == "any" and any(
                (wid in futures or target.status in ("done", "failed", "interrupted", "killed"))
                and not (merge and target.status == "done"
                         and (target.dispatch_preflight or {}).get("base_owner") in pending)
                for wid in ids if wid not in pending and wid not in self._followups
                and (target := self.workers.get(wid)) is not None)
        if tpl.coordination_only and pending and not ready_to_continue and not self._mailbox_size(worker.id, urgent_only=True):
            if notice := pending_assignment_notice(self, worker, pending, public=watch is not None):
                return notice
        if not futures and not ready_to_continue and not ((merge or include_receipts) and ids):
            if jobs and jobs.active:
                return jobs.wait(args,deadline,until)
            return "没有需要等待的异步子 worker"

        # An unspecific join is woken by a result, message, cancellation or
        # actual run budget. Do not spend another turn reissuing the same wait.
        interrupted = False
        job_ready = False
        staged: set = set()
        early_notes: list[str] = []
        waiting_board = merge and self._board.open_for(worker.id)
        incremental = merge and deferred and (tpl.coordination_only or waiting_board) and until=="all" and not verification_run(worker)
        started=[]
        checkpoint = ""
        join = self._join(worker, pending, until) if pending and not ready_to_continue else contextlib.nullcontext()
        mailbox = self._mailbox(worker.id)
        wait_start=time.monotonic()
        with join as cycle:
            if cycle:
                return cycle
            while pending and not ready_to_continue:
                cursor=mailbox.cursor()
                self._beat(worker.id)
                if jobs and jobs.finished():
                    job_ready=True
                    break
                if self._mailbox_size(worker.id, urgent_only=True):
                    interrupted = True
                    break
                for wid in list(pending):
                    future = self._futures.get(wid, pending[wid])
                    mailbox.watch(future)
                    pending[wid] = future
                    if future.done():
                        pending.pop(wid)
                if incremental and pending:
                    completed = [wid for wid in ids if wid in futures and wid not in pending
                                 and futures[wid] not in staged and self.workers[wid].status=="done"]
                    if completed:
                        waiting_board = self._board.open_for(worker.id)
                        if waiting_board or has_early_check(self,worker,completed):
                            staged.update(futures[wid] for wid in completed)
                            collect_slices(self, worker, completed)
                            if tpl.coordination_only:
                                ready_to_continue = check_ready(self, worker, early_notes)
                            if waiting_board:
                                from .board_dispatch import fill
                                additional,failures=fill(self,worker,tpl)
                                started.extend(additional)
                                early_notes.extend(failures)
                            # The same owner may have been woken for a repair while siblings are busy.
                            for wid in ids:
                                if wid in futures and (current := self._futures.get(wid)) is not None and current is not futures[wid]:
                                    futures[wid]=pending[wid]=current
                ready_to_continue |= until == "any" and len(pending) < initial_pending
                if pending and not ready_to_continue:
                    if watch and (checkpoint := watch.observe(pending)):
                        break
                    remaining, timeout_reason = self._wait_time_remaining(worker, deadline)
                    if remaining <= 0:
                        break
                    # Only explicit commit watches need a filesystem fallback for external Git.
                    mailbox.wait(cursor,min(0.5 if watch else 15, remaining))

        lines = ["等待已返回：至少一个 worker 结束。请根据终态和产物确认哪些任务可以开工。"] if ready_to_continue else []
        repairs = []
        rechecks = recheck_targets(self, worker, [self.workers[w] for w in ids if w in self.workers]) if deferred else ()
        for wid in ids:
            target = self.workers.get(wid)
            if target is None:
                lines.append(f"- {wid}: 不存在")
            elif wid in pending:
                state = "排队中" if target.status == "queued" else "仍在运行"
                if ready_to_continue:
                    lines.append(f"- {wid}: {state}（继续在后台执行）")
                    continue
                idle = round(time.time() - self._beats.get(wid, time.time()), 1)
                suspect = wid in getattr(self, "_suspect_workers", set())
                detail = "，可用 inspect_worker 查看" if suspect else ""
                lines.append(f"- {wid}: {state}（距上次心跳 {idle} 秒{detail}）")
            else:
                summary = clip_text(target.report.summary if target.report else "", 1000, "worker 报告")
                handoff = target.report.review_commit if target.report else ""
                stage = f"已提交 {handoff[:12]}，待独验签收" if handoff else target.status
                if (tpl.dispatch_acceptance == "requirement" and target.report and target.report.verdict != "PASS"
                        and (head := target.report.slice_revision.get("head"))):
                    hint = ("请按原目标补齐证据，直接运行本地自测。" if development_checks(self.wf, self.wf.workers[target.template])
                            else f"仅在核对检查修订后加 check_revision={head}。")
                    repairs.append(f"{wid} 本轮 {target.report.verdict}，工作树提交 {head}。"
                                   f"续派用 after_delivery={target.delivery}。{hint}")
                    if wid in rechecks:
                        repairs.append(f"若该提交已在本层整合，换人复验用 dispatch 的子项 "
                                       f'{{"task":"按原目标复验 {wid}","recheck_of":"{wid}"}}，自动沿用全部目标。')
                if deferred and target.parent_id == worker.id:
                    stage += f"（第 {target.delivery} 轮，指定该版时用 after_delivery={target.delivery}）"
                lines.append(f"- {wid}: {stage} — {summary or '（无报告）'}")
                if deferred and target.report and target.parent_id == worker.id:
                    for note in target.report.evidence:
                        if note.startswith(PROPOSED_ENTRY):
                            lines.append(clip_text(note, 600, "入口建议"))
        if checkpoint:
            lines.insert(0, checkpoint)
        elif job_ready:
            lines.append("后台任务已退出，结果随下一条消息送达。")
        elif interrupted:
            lines.append("（收到新的 worker 消息，提前结束等待；下一轮处理消息）")
        elif pending and not ready_to_continue:
            lines.append(f"（{timeout_reason}，结束本次等待）")
        merged = collect_slices(self, worker, (wid for wid in ids if wid not in pending and (
            not deferred or self.workers[wid].status == "done"))) if merge else []
        if merge and self._board.open_for(worker.id):
            from .board_dispatch import fill
            additional,failures=fill(self,worker,tpl)
            started.extend(additional)
            lines.extend(failures)
        if started:
            lines.insert(0,"新就绪的任务已开放认领，启动 "+", ".join(started)+"。用 wait 汇合。")
        if include_receipts:
            with self._lock:
                finished = [self.workers[wid] for wid in ids
                            if wid in self.workers and wid not in pending and wid not in self._followups
                            and self.workers[wid].status in ("done", "failed")]
                receipts = wait_receipt_lines(finished)
                if deferred_acceptance(self.wf):
                    # Keep the owner, delivery number and next action ahead of
                    # potentially long hash lists, even in the compact journal.
                    lines.extend(receipts)
                    if note := handoff_limitations(finished):
                        lines.insert(0, note)
                    if merged and (note := integration_context(self, worker, omit={w.id for w in finished})):
                        lines.insert(0, note)
                else:
                    lines[:0] = receipts
        if tpl.coordination_only and not pending and not merged:
            reviewer = next((w for wid in ids if (w := self.workers.get(wid)) and w.template == tpl.required_review
                             and w.report and wid not in self._followups and w.status in ("done","failed")), None)
            if reviewer and reviewer.report and reviewer.status == "done" and reviewer.report.verdict == "PASS":
                lines.insert(0, "独验已通过。核对本轮交付后直接 report 签发。非阻塞建议放进报告，保留已验产物与提交。")
            elif reviewer and reviewer.report and verification_run(worker) and reviewer.report.verdict != "PASS":
                lines.insert(0, f"正式独验已交回 {reviewer.report.verdict}。核实缺口后直接 report，列出未交付行为和证据。"
                             "本轮只读复验，无需重复已通过的检查或再派人核查相同结论。")
        lines[:0] = [*repairs, *merged]
        verified = verification_run(worker) and not pending and any(
            (item := self.workers.get(wid)) and verification_run(item) and item.status == "done" for wid in ids)
        if (merged or verified) and tpl.coordination_only and not started:
            plan = delivery_plan(self, worker)
            if not plan.pending and (options := available_commands(plan.commands)):
                lines.insert(0, options.strip())
            for entry in plan.commands:
                if entry.preview:
                    lines.insert(0, f"已交付托管预览 {entry.preview.name}。整合构建完成后用 bash 原样执行 "
                                 f"{json.dumps(entry.argv, ensure_ascii=False)}。无需让子 Worker 保活。")
            if plan.pending:
                lines.insert(0, plan.pending)
                if coverage := pending_product_checks(self, worker, plan):
                    lines.insert(0, coverage)
            elif verified and worker.check_scope and not worker.checks_passed:
                lines.insert(0, "整合检查已冻结。用 run_checks({}) 重跑原范围。已交回的同版失败脚本修正由宿主"
                                "核对原负责人、新回执和文件摘要，不要提交临时脚本。")
            elif deferred and not plan.work_pending and not worker.checks_passed:
                review = "独验由整合检查通过后派出。你和独验各自" if tpl.required_review else "主控"
                lines.insert(0, ("已收回隔离核验结果。" if verified else "已收齐本轮实现。")
                             + "现在由你运行整合 run_checks，首次绑定 check_scope，"
                             f"用已提交入口与 covers 对应原验收项。{review}在 browser 操作，checkpoints 填验收项原名即可留下最终画面。")
        if merged and deferred:
            check_ready(self, worker, early_notes)
        lines[:0]=early_notes
        if self.max_total_tokens and self.total_tokens >= self.max_total_tokens:
            lines.append("⚠ 整轮总预算已耗尽：不要继续 spawn；先 inspect 空转 worker，"
                         "必要时 stop_worker，然后收敛报告。")
        wake = ("commit" if checkpoint else "job" if job_ready else "message" if interrupted else
                "child" if ready_to_continue or not pending else
                "stop" if self._worker_interrupt_reason(worker) else "timeout")
        outcome = {"wake":wake,"started":started, "pending":sorted(pending),"children":[
            {"id":wid,"status":target.status,"delivery":target.delivery,
             "verdict":target.report.verdict if target.report else None,
             "work_id":(target.dispatch_preflight or {}).get("work_id")}
            for wid in ids if (target:=self.workers.get(wid))]}
        incomplete = {row["id"]: row["delivery"] for row in outcome["children"]
                      if row["id"] not in pending and row["status"] == "failed"
                      and row["verdict"] and row["verdict"] != "PASS"}
        self.log.append("worker_awakened", worker_id=worker.id, delivery=worker.delivery,
                        reason=wake, elapsed=round(time.monotonic()-wait_start, 3), pending=sorted(pending),
                        **({"observed_incomplete": incomplete} if incomplete else {}))
        return ToolOutput("\n".join(lines),outcome)
