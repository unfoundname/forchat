"""Worker mailbox injection for the execution loop."""
from __future__ import annotations

import json
import time
from subprocess import SubprocessError
from typing import Any

from ..primitives.report_read import resolve_report_target
from ..primitives.schema import text as input_text
from ..primitives.types import WorkerInstance
from ..primitives.workspace import check_declared_paths, scope_grant_problem, worker_root
from .definition import WorkerTemplate
from .delivery.release_notes import redundant_assignment
from .delivery.workbench_revision import current_workbench_signoff, prepare_workbench_revision
from .dispatch_paths import repair_write_paths
from .followup_scope import bind_followup
from .runtime_host import WorkflowHost
from .runtime_updates import append_updates
from .workflow_gates import deferred_acceptance, development_checks, file_write_operations


class MailboxMixin(WorkflowHost):
    def _request_stop(self, worker_id):
        import threading

        self._stop_events.setdefault(worker_id, threading.Event()).set()
        self._mailbox(worker_id).wake()

    def _notify_interrupted_owner(self, worker, reason):
        """Wake the dispatcher on a failed attempt before it assigns a duplicate owner."""
        if not worker.parent_id or not development_checks(self.wf, self.wf.workers[worker.template]):
            return
        with self._lock:
            parent = self.workers.get(worker.parent_id)
            if (not parent or parent.status != "running" or parent.report is not None
                    or self._worker_interrupt_reason(parent)):
                return
            cause = {"truncated":"连续输出截断", "partial_stream":"响应中断",
                     "stream_failed":"请求失败"}.get(reason,reason)
            self._queue_input(parent, f"{worker.id} 第 {worker.delivery} 轮因 {cause} 未交付。"
                              f"原工作树和验收目标已保留。现在用 send 指向 {worker.id}，"
                              f"after_delivery={worker.delivery}，说明如何分段完成剩余工作。"
                              "不要用 dispatch 重复派同一需求，其他任务可继续并行。", sender=worker.id)

    def _drain_mailbox(self, worker_id: str) -> list[dict[str, Any]]:
        with self._lock:
            mailbox = self._mailboxes.get(worker_id)
        return mailbox.drain() if mailbox is not None else []

    def _mailbox_size(self, worker_id: str, *, urgent_only=False) -> int:
        with self._lock:
            mailbox = self._mailboxes.get(worker_id)
        return mailbox.size(urgent_only=urgent_only) if mailbox is not None else 0

    def _is_control_sender(self, worker: Any, sender: str) -> bool:
        if sender == "host" or sender is not None and sender == worker.parent_id:
            return True
        ancestor = self.workers.get(worker.parent_id)
        while ancestor is not None and ancestor.parent_id is not None:
            ancestor = self.workers.get(ancestor.parent_id)
        return ancestor is not None and sender == ancestor.id

    def steer(self, worker_id, text, *, expected_delivery=None, request_id=None):
        """Enqueue once for the selected instance and the delivery visible to the sender."""
        with self._lock:
            worker = self.workers.get(worker_id)
            if worker is None or (expected_delivery is not None and worker.delivery != expected_delivery):
                return False
            if request_id:
                for queued in self.log.query(type="user_steering_queued"):
                    if queued.get("request_id") == request_id:
                        return (queued.get("worker_id") == worker_id and queued.get("delivery") == worker.delivery
                                and queued.get("text") == text)
            if (worker.report is not None or worker.status not in ("running", "pending", "queued")
                    or self._worker_interrupt_reason(worker) or worker.id in self._followups):
                return False
            self._queue_input(worker, text, kind="steering", sender="host", request_id=request_id)
            return True

    def _queue_input(self, worker: Any, text: str, *, kind="message", sender="host", command_plan=None,
                     request_id=None, followup_scope=None) -> dict:
        """Journal before enqueue; a snapshot cursor acknowledges consumption."""
        with self._lock:
            self._input_seq += 1
            item = {"kind": kind, "sender": sender, "text": text, "input_seq": self._input_seq}
            event = "worker_message_queued" if kind in ("message", "progress") else "user_steering_queued"
            plan_fields = {"command_plan": command_plan, "delivery": worker.delivery + 1} if command_plan else {}
            if followup_scope:
                item["followup_scope"] = followup_scope
            if request_id:
                plan_fields.update(request_id=request_id, delivery=worker.delivery)
            self.log.append(event, worker_id=worker.id, **item, chars=len(text), **plan_fields)
            self._mailbox(worker.id).put(item)
            return item

    def _inject_mailbox(self, worker: Any, messages: list[dict]) -> None:
        for item in self._drain_mailbox(worker.id):
            sequence = int(item.get("input_seq") or 0)
            if sequence and sequence <= worker.input_seq:
                continue
            text = str(item.get("text") or "")
            if self._is_control_sender(worker, item.get("sender", "host")):
                worker.last_instruction = text
            if item.get("kind") in ("steering", "resume"):
                messages.append({
                    "role": "user",
                    "content": f"（来自宿主的最新指令：{text}）",
                })
                self.log.append("user_steering", worker_id=worker.id, delivery=worker.delivery,
                                input_seq=sequence, text=text, chars=len(text))
            else:
                sender = str(item.get("sender") or "worker")
                label = "进度，无需回复" if item.get("kind") == "progress" else "worker message"
                messages.append({
                    "role": "user",
                    "content": f"（来自 {sender} 的 {label}：{text}）",
                })
                self.log.append("worker_message", worker_id=worker.id, delivery=worker.delivery, sender=sender,
                                input_seq=sequence, text=text, chars=len(text))
            if scope := item.get("followup_scope"):
                messages.append({"role":"user", "content":bind_followup(worker, scope)})
            worker.input_seq = max(worker.input_seq, sequence)
        append_updates(self, worker, messages)

    def _tool_send_worker(self, worker: Any, tpl: Any, args: dict) -> str:
        try:
            target_id = input_text(args.get("worker_id"), "send_worker.worker_id").strip()
            text = input_text(args.get("message"), "send_worker.message").strip()
        except ValueError as exc:
            return f"错误：{exc}"
        if len(text) > 4000:
            return (f"错误：send_worker.message 超过 4000 字符（本次 {len(text)}），未发送；"
                    "请只发本轮差分、验收条件和来源报告的 Worker ID/交付轮次。")
        target, error = resolve_report_target(self.workers, target_id)
        if target is None:
            return error
        target_id = target.id
        progress = args.get("progress_only", False)
        if type(progress) is not bool:
            return "错误：progress_only 应为布尔值。"
        if progress:
            upward = development_checks(self.wf, tpl) and target_id == worker.parent_id
            downward = deferred_acceptance(self.wf) and target.parent_id == worker.id
            if set(args) - {"worker_id", "message", "progress_only"} or not (upward or downward):
                return "错误：信息仅能同步给直属上级或子项，不能同时指定返修目标或交付轮次。"
            if not self.post_message(target_id, text, sender=worker.id, progress_only=True):
                return f"{target_id} 当前没有在执行，未唤醒或续派。需要处理具体缺陷时发送返修目标。"
            return f"已发送给 {target_id}，供下一步参考，不打断等待。"
        if "write_paths" in args:
            if not self._is_control_sender(target, worker.id):
                return "错误：只有控制方能向该实例派修文件。"
            root = worker_root(target, self.workspace)
            target_tpl = self.wf.workers[target.template]
            try:
                paths = repair_write_paths(args["write_paths"], target, self.worktree_factory, root)
                problem = scope_grant_problem(root, paths, target.scope)
            except ValueError as exc:
                problem = str(exc)
            if not problem:
                writes = file_write_operations(target_tpl.tools, require_check_receipt=target_tpl.require_check_receipt)
                denied = check_declared_paths(root, paths, self.guard, target.scope,
                                              write_tools=tuple(name for name in writes if name in self.external),
                                              parent_scope=worker.scope, commands=target_tpl.command_scope or (),
                                              command_available="bash" in target_tpl.tools and "bash" in self.external)
                if denied:
                    problem = denied[1]
            if problem:
                hint = ("续派独验时，省略 write_paths，消息中给出提交、证据和待复验断言。"
                        "需要修改时发给原路径负责人。"
                        if target_tpl.dispatch_acceptance == "review" else "请联系原路径负责人。")
                return f"错误：未向 {target_id} 发送，所需写路径不在其授权内。{problem}。{hint}"
        if target.report is not None and text.lower().strip(" 。！.!") in {
            "继续", "再做一下", "再继续", "接着做", "继续做", "继续收尾", "continue", "try again",
        }:
            return "错误：续派请写明本轮待改项、交付给谁、可用的文件或接口，以及如何判断完成。"
        after = args.get("after_delivery")
        if "after_delivery" in args and (type(after) is not int or after < 1):
            return "错误：after_delivery 须为该 worker 已交付的正整数轮次。"
        if (after is None or target.delivery == after) and (reason := redundant_assignment(
            self, worker, self.wf.workers[target.template], text, target=target
        )):
            return f"未续派 {target_id}，{reason}"
        options = {}
        if "acceptance_cases" in args:
            if args["acceptance_cases"] is None:
                return "错误：追加验收项不能为空"
            options["acceptance_cases"] = args["acceptance_cases"]
        advisory = ""
        if "check_revision" in args:
            if not isinstance(args["check_revision"], str):
                return "错误：check_revision 须为完整 Git 提交。"
            if "command_plan" in args:
                return "错误：检查基准修订和命令计划修订须分别续派。"
            if development_checks(self.wf, self.wf.workers[target.template]):
                if worker.id != target.parent_id or after is None:
                    return "错误：原需求的检查修订须由直属父 Worker 按交付轮次续派。"
                advisory = "。已按原需求续派自测，未批准或重绑任何检查版本。合入后仍需整合验收和独验。"
            else:
                options["check_revision"] = args["check_revision"]
        if "command_plan" in args:
            try:
                options["command_plan"] = prepare_workbench_revision(self, worker, target, after, args["command_plan"])
            except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError, SubprocessError) as exc:
                return f"错误：未续派 {target_id}，命令计划不可用：{exc}"
        if ("check_revision" not in options and (after is None or target.delivery == after)
                and self._is_control_sender(target, worker.id)
                and current_workbench_signoff(self, target, options.get("command_plan"))):
            return (f"已复用 {target_id} 第 {target.delivery} 轮的通过回执，当前候选和冻结阶段均有效。"
                    "本次未续派，请调用 read_worker_report 读取已签收结果。")
        if (worker.parent_id and target.parent_id == worker.parent_id and target.id != worker.id
                and set(args) <= {"worker_id", "message", "progress_only"}):
            # Commit exactly one delivery under the same lock as report acceptance.
            # A peer is never allowed to start a new round or acquire new permissions.
            with self._lock:
                if target.status not in ("killed", "interrupted") and (
                        target.status in ("done", "failed") or target.report is not None):
                    parent = self.workers.get(worker.parent_id)
                    if (not self._run_active or not parent or parent.status != "running" or parent.report
                            or self._worker_interrupt_reason(parent)):
                        return f"错误：{target_id} 已交付且上级不在执行，未投递。请把信息写入本轮报告。"
                    notice = f"给 {target_id} 第 {target.delivery} 轮的补充信息，由你判断是否需要续派。\n{text}"
                    self._queue_input(parent, notice, sender=worker.id)
                    return f"{target_id} 已结束，消息已转交共同上级 {parent.id}。未启动新一轮。"
                if self.post_message(target_id, text, sender=worker.id):
                    return f"已发送给 {target_id}（{len(text)} 字符），目标当前第 {target.delivery} 轮"
                return f"错误：{target_id} 当前不可接收消息。"
        refusal = ""
        try:
            accepted = self.post_message(target_id, text, sender=worker.id, after_delivery=after, **options)
        except (OSError, RuntimeError, ValueError, SubprocessError) as exc:
            if "check_revision" in options:
                return f"错误：未续派 {target_id}，检查基准未能重新绑定：{exc}"
            if not isinstance(exc, ValueError):
                raise
            accepted, refusal = False, str(exc)
        if not accepted:
            if (target.status == "running" and target.report is None and target.parent_id == worker.id
                    and (after == target.delivery or after is None and "acceptance_cases" in options)):
                return (f"错误：未续派 {target_id}。第 {target.delivery} 轮仍在执行，尚无本轮报告。"
                        "用 wait 收取后再选返修目标。仅补充信息请单发 worker_id、message 和 progress_only=true。")
            if refusal:
                return f"错误：未续派 {target_id}，{refusal}"
            if after is not None:
                return (f"错误：未续派 {target_id}（请求基于第 {after} 轮，当前第 {target.delivery} 轮）。"
                        "先核对最新报告和运行状态。已有返修在执行时用 wait 收取，不要反复递增轮次。")
            return f"错误：worker {target_id} 已结束，消息未送达"
        confirmed = ("，已重新绑定原检查范围" if "check_revision" in options else
                     " 与已核对的命令计划" if "command_plan" in options else "")
        if deferred_acceptance(self.wf):
            with self._lock:
                current = self._followups.get(target_id, {}).get("delivery", target.delivery)
            confirmed += f"，目标当前第 {current} 轮"
        return f"已发送给 {target_id}（{len(text)} 字符）{confirmed}{advisory}"

    def _tool_inspect_worker(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        """只读视察：不重启、不停；父 agent 据此判断是否真的偏离。"""
        target_id = str(args.get("worker_id") or "")
        target, error = resolve_report_target(self.workers, target_id)
        if target is None:
            own = [item.id for item in self.workers.values() if item.parent_id == worker.id]
            return f"{error}。本轮直属实例：{', '.join(own) or '尚无'}"
        target_id = target.id
        try:
            tail = max(1, min(30, int(args.get("tail") or 8)))
        except (TypeError, ValueError):
            return "错误：tail 应为 1 至 30 的整数"
        now = time.time()
        idle = round(now - self._beats.get(target_id, now), 1)
        lines = [
            f"worker {target.id} [{target.template}] status={target.status}",
            f"task: {target.task}",
            f"delivery: {target.delivery}  parent: {target.parent_id or '(root)'}",
            f"scope: {json.dumps(target.scope, ensure_ascii=False)}（空表示工作区边界内按工具授权）",
            f"交付路径: {json.dumps((target.dispatch_preflight or {}).get('outputs', []), ensure_ascii=False)}",
            f"idle: {idle}s  suspect: {target_id in getattr(self, '_suspect_workers', set())}",
            f"budget: {json.dumps(target.budget.snapshot(), ensure_ascii=False)}",
        ]
        events = [e for e in self.log.read() if e.get("worker_id") == target_id]
        lines.append(f"recent events (last {min(tail, len(events))}):")
        for event in events[-tail:]:
            kind = event.get("type", "?")
            if kind in ("tool_call", "tool_result"):
                text = event.get("arguments") or event.get("result") or ""
                lines.append(f"- {kind} {event.get('tool', '?')}: {str(text)[:200]}")
            elif kind == "assistant_message":
                lines.append(f"- assistant: {str(event.get('text', ''))[:200]}")
            elif kind == "round_finish":
                lines.append(f"- round_finish {event.get('finish_reason', '')}")
            else:
                lines.append(f"- {kind}")
        return "\n".join(lines)
