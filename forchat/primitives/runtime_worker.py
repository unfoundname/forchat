"""WorkerMixin：单个 worker 的会话循环（唯一执行循环）与流式解析。"""
from __future__ import annotations

import json
import os
import threading
import time
from uuid import uuid4

from ..text import TOOL_RESULT_CONTEXT_CHARS
from ..tool_aliases import resumed_tool_context
from . import runtime_resources
from .agent_scope import AgentScope, ExtensionError
from .repair_progress import ReportProgress
from .report_read import worker_report_context
from .retry_policy import connection_lost, direct_recovery, model_end
from .runtime_compact import _message_chars, sanitize_tool_messages
from .runtime_errors import ModelStreamError
from .runtime_host import ExecutionHost
from .runtime_images import image_message
from .runtime_launch import first_turn_recovery, repeatable_tools
from .runtime_model_retry import stream_round_with_retry
from .runtime_pause import wait_for_control
from .runtime_tool_pipeline import execute_batch
from .types import WorkerInstance
from .workspace import (
    delivery_output_fields,
    dispatch_start_problem,
    start_output_baseline,
    worker_root,
)


def report_retry_message(continue_delivery: bool) -> str:
    if continue_delivery:
        return ("（当前续派任务刚开始。按本轮授权使用工具完成当前任务并验证，"
                "完成或确认具体阻塞后再调用 report。上一轮结果仅供参考。）")
    return ("（你还没有调用 report。现在必须立即调用 report："
            "已完成就写结论；没完成就写清未完成项和阻塞原因。不要再展开新探索。）")


class WorkerMixin(ExecutionHost):

    _image_message = staticmethod(image_message)

    def _worker_interrupt_reason(self, worker: WorkerInstance) -> str | None:
        if self._hard_stopped or worker.id in self._hard_workers:
            return "budget_hard"
        stop_event = self._stop_events.get(worker.id)
        if self._continuation_cancelled.is_set() or (stop_event is not None and stop_event.is_set()):
            return "stopped"
        if self._wait_time_remaining(worker, float("inf"))[0] <= 0:
            return "wall_clock"
        return None

    def _run_worker_inner(
        self, worker: WorkerInstance, resume: dict | None = None, run_hooks: bool = True
    ) -> None:
        tpl = self.wf.workers[worker.template]
        recovery = first_turn_recovery(self, worker)
        root = worker_root(worker, self.workspace)
        if failure := dispatch_start_problem(
            worker, root, self.guard, self.log, resumed=resume is not None, require_receipt=tpl.require_check_receipt,
        ):
            messages = (resume or {}).get("messages") or self._initial_messages(worker, tpl)
            self._save_worker_state(worker, messages, 0, False)
            reason, detail = failure
            self._finish(worker, reason, reported=False, last_text=detail)
            return
        worker.status = "running"
        started = time.time()
        worker.wall_charge_at = started
        self.log.append("worker_started", worker_id=worker.id, template=worker.template,
                        depth=worker.depth, delivery=worker.delivery,
                        **delivery_output_fields(worker),
                        **start_output_baseline(worker, self.workspace))
        if worker.id == self._root_id:
            self._submit_recovered_children()
        if run_hooks and (recovery is None or recovery.claim_hooks()):
            # 续跑时不重放 on_start：它上次已经跑过，重放会重复派生
            self._run_hooks(worker, "on_start")

        messages = (resume or {}).get("messages") or self._initial_messages(worker, tpl)
        last_text = ""
        reported = False
        if resume:
            # 断点续跑：从快照里的 messages 继续；轮次清零（max_rounds 是"单次会话"的闸）
            messages = resumed_tool_context(messages)
            worker.restore_published_tools(resume)
            worker.snapshot_offset = -1 if resume.get("launch_recovery") else len(messages)
            reported = bool(resume.get("reported", False))
            self.log.append("worker_snapshot_loaded", worker_id=worker.id,
                            resume_round=resume.get("round", 0), messages=len(messages))
        self._live_messages[worker.id] = messages
        if not resume and repeatable_tools(self, tpl):
            # A verifier can lose its host inside the first tool call, before the
            # usual end-of-round checkpoint has ever been written.
            self._save_worker_state(worker, messages, 0, False)
        agent = AgentScope(self, worker, tpl, resume)
        try:
            with agent:
                reason, reported, last_text = self._drive_agent(agent, tpl, resume, recovery, reported)
        except ExtensionError as exc:
            reason = self._worker_interrupt_reason(worker) or "agent_error"
            reported = False
            if reason == "agent_error":
                last_text = str(exc)
                self.log.append("worker_error", worker_id=worker.id, delivery=worker.delivery,
                                error=last_text, reason=reason)
            elif reason == "stopped":
                self.log.append("worker_stop_requested", worker_id=worker.id, round=agent.round)

        self._charge_worker_wall(worker)
        worker.wall_charge_at = None
        self._save_worker_state(worker, self._live_messages[worker.id], agent.round, reported)
        if recovery is not None:
            self._first_turn_recovery = None
        self._finish(worker, reason, reported=reported, last_text=last_text)

    def _prepare_step(self, agent, tpl, messages):
        worker, rnd = agent.worker, agent.round
        if nudge := self._before_step(worker, tpl, rnd, background=bool(agent.jobs.active)):
            messages.append({"role": "user", "content": nudge})
        self._charge_worker_wall(worker)

        # 预算是"记账"不是"闸"：超一点点继续跑，只留事件；真正会打断的只有墙钟
        if worker.budget.exhausted() and not worker.budget.soft_logged:
            worker.budget.soft_logged = True
            self.log.append("budget_exceeded", worker_id=worker.id,
                            budget=worker.budget.snapshot())
        if self._budget_tripped and not self._total_budget_logged:
            self._total_budget_logged: bool = True
            self.log.append("run_budget_exceeded", worker_id=worker.id,
                            total_tokens=self.total_tokens, limit=self.max_total_tokens)

        orphaned_tool_messages = sanitize_tool_messages(messages, worker.compression)
        if orphaned_tool_messages:
            worker.snapshot_offset = -1
            self.log.append("tool_history_sanitized", worker_id=worker.id,
                            round=rnd, removed=orphaned_tool_messages)
        self._trim_context(worker, messages, rnd)
        chars = sum(map(_message_chars, messages))
        image_count = sum(
            1 for item in messages
            if isinstance(item.get("content"), list)
            for part in item["content"]
            if isinstance(part, dict) and part.get("type") == "image_url"
        )
        self.log.append("worker_context", worker_id=worker.id, delivery=worker.delivery, round=rnd,
                        messages=len(messages), chars=chars, images=image_count)

    def _drive_agent(self, agent, tpl, resume, recovery, reported):
        """Host driver: the registered controller selects the next effect after every observation."""
        worker = agent.worker
        messages = self._live_messages[worker.id]
        max_rounds = self.round_limit(tpl)
        reason = "stop"
        last_text = ""
        truncated_retries = 0
        empty_truncations = 0
        report_retries = 0
        report_progress = ReportProgress()
        max_rounds_grace = False
        deadline_nudged = False
        decision = None
        # 默认不限轮数：协调型 worker 跑几十上百轮是正常的，真正的闸是预算与墙钟。
        while True:
            if worker.repair_progress.get("stalled"):
                reason = "repair_stalled"
                break
            wait_for_control(self, worker, messages)
            if interrupt := self._worker_interrupt_reason(worker):
                reason = interrupt
                if reason == "stopped":
                    self.log.append("worker_stop_requested", worker_id=worker.id, round=agent.round)
                break
            agent.jobs.deliver()
            self._inject_mailbox(worker, messages)
            if decision is None:
                decision = agent.decide("start")
            if decision["op"] == "stop":
                break
            mode, max_rounds_grace = self._round_mode(
                worker, messages, agent.round, max_rounds, max_rounds_grace, reported,
            )
            if mode not in ("normal", "report_only"):
                reason = mode
                break
            report_only = mode == "report_only"
            if (max_rounds is not None and not deadline_nudged
                    and max_rounds - agent.round <= 2):
                left = max(0, max_rounds - agent.round)
                messages.append({
                    "role": "user",
                    "content": (f"（只剩 {left} 轮。必须立即调用 report，先把当前结论/失败原因"
                                "交回；不要再做新的探索或截图。）"),
                })
                self.log.append("report_deadline_nudge", worker_id=worker.id,
                                round=agent.round, rounds_left=left)
                deadline_nudged = True
            agent.round += 1
            self._prepare_step(agent, tpl, messages)
            if interrupt := self._worker_interrupt_reason(worker):
                reason = interrupt
                break
            model_step = decision["op"] == "model"
            if not model_step:
                text, truncated, reasoning, direct_retry = "", False, "", False
                calls = [{"id":"direct-" + uuid4().hex, "name":decision["name"],
                          "arguments":json.dumps(decision["arguments"],ensure_ascii=False)}]
            else:
                direct_retry = direct_recovery(truncated_retries)
                try:
                    text, calls, truncated, reasoning = stream_round_with_retry(
                        self, worker, tpl, messages, agent.round, direct_retry=direct_retry,
                    )
                except Exception as exc:                     # noqa: BLE001
                    # 模型/网络层炸了：只让这一个 worker 失败，不掀翻整次运行
                    if interrupt := self._worker_interrupt_reason(worker):
                        reason = interrupt
                        self.log.append("worker_hard_stopped", worker_id=worker.id,
                                        detail=f"{type(exc).__name__}: {exc}")
                        break
                    reason = model_end(exc)
                    self.log.append("worker_error", worker_id=worker.id, delivery=worker.delivery,
                                    transport_interrupted=connection_lost(exc), error=f"{type(exc).__name__}: {exc}")
                    detail = f"（异常：{type(exc).__name__}: {exc}）"
                    last_text = detail if isinstance(exc, ModelStreamError) else last_text or detail
                    break
                last_text = text

            if interrupt := self._worker_interrupt_reason(worker):
                reason = interrupt
                break

            if truncated:
                # Discard incomplete calls and ask for a complete smaller action
                # in the same delivery. Only the active controller decides to stop.
                if calls:
                    self.log.append("truncated_calls_dropped", worker_id=worker.id, round=agent.round, count=len(calls))
                truncated_retries += 1
                empty_truncations = empty_truncations + 1 if not calls and not text.strip() else 0
                decision = agent.decide("truncated", attempt=truncated_retries)
                if decision["op"] != "stop":
                    messages.append({"role": "assistant",
                                     "content": text or "（响应被截断）"})
                    note = self._truncation_notice(worker, tpl, attempt=truncated_retries)
                    if calls:
                        note += "未执行这批不完整的调用。先交最小完整参数或单个文件，后续分批提交。"
                    messages.append({"role": "user", "content": note})
                    self.log.append("truncated_output_retry", worker_id=worker.id,
                                    round=agent.round, attempt=truncated_retries, empty_truncations=empty_truncations)
                    continue
                reason = "truncated"
                self.log.append("truncated_output_giveup", worker_id=worker.id,
                                round=agent.round)
                break
            truncated_retries = 0
            empty_truncations = 0

            if not calls:
                decision = agent.decide("text", text=text)
                if decision["op"] == "tool":
                    if text:
                        messages.append({"role":"assistant","content":text})
                    continue
                if worker.report is None and decision["op"] == "model":
                    report_retries += 1
                    continue_delivery = (agent.round == 1 and worker.delivery > 1 and resume is not None
                                         and resume.get("round") == 0 and (max_rounds is None or max_rounds - agent.round > 2))
                    messages.append({"role": "assistant",
                                     "content": text or "（未调用工具，转为收口提醒）"})
                    messages.append({
                        "role": "user",
                        "content": ("未完成项仍在本轮，请执行修复、派修或复验；确实受阻时按 report 的 blocker 说明交回。"
                                    if worker.pending_repair else report_retry_message(continue_delivery)),
                    })
                    self.log.append("report_retry", worker_id=worker.id,
                                    round=agent.round, attempt=report_retries, continue_delivery=continue_delivery)
                    continue
                self._save_worker_state(worker, messages, agent.round, reported)
                if worker.pending_repair and (result := self._resume_pending(worker, tpl)):
                    messages.append({"role": "user", "content": "返修任务汇合情况：" + worker_report_context(result, TOOL_RESULT_CONTEXT_CHARS)})
                    report_retries = 0
                    decision = agent.decide("recovered")
                    continue
                reason = "repair_no_action" if worker.pending_repair else "stop"
                break

            if model_step:
                choice = agent.decide("proposal", text=text, calls=calls)
                if choice["op"] != "execute":
                    reason = "proposal_declined"
                    break
            report_retries = 0
            messages.append(
                {
                    "role": "assistant",
                    "content": text or None,
                    **({"reasoning_content": reasoning} if reasoning or direct_retry else {}),
                    "tool_calls": [
                        {"id": c["id"], "type": "function",
                         "function": {"name": c["name"], "arguments": c["arguments"]}}
                        for c in calls
                    ],
                }
            )
            results, result = execute_batch(
                agent, tpl, calls, messages, source="model" if model_step else "agent",
                report_only=report_only, recovery=recovery,
            )

            if blocked := report_progress.observe(self, worker, calls, result, messages):
                reason, last_text = "report_stalled", blocked
                break
            self._save_worker_state(worker, messages, agent.round, reported)
            if recovery is not None:
                self._first_turn_recovery = recovery = None
            if interrupt := self._worker_interrupt_reason(worker):
                reason, reported = interrupt, False
                break
            if worker.repair_progress.get("stalled"):
                reason = "repair_stalled"
                break
            if worker.restart_requested:
                # 同一个 worker 实例自重启：清空对话，事实保留
                worker.restart_requested = False
                decision = None
                messages = self._restart_messages(worker, messages)
                agent.round = 0
                reported = False
                worker.report = None
                last_text = ""
                worker.wall_charge_at = time.time()
                worker.snapshot_offset = -1    # 新会话，快照要 reset
                self._live_messages[worker.id] = messages
                self.log.append("worker_restarted", worker_id=worker.id, delivery=worker.delivery, task=worker.task)
                continue
            if worker.report is not None:
                # report 是显式的完成信号：本轮结束，不再请求下一轮
                reported = True
                reason = "stop"
                break
            decision = agent.decide("tools", results=results, text=text)
        return reason, reported, last_text

    def _stream_round(
        self, worker: WorkerInstance, tpl, messages: list[dict], rnd: int,
    ) -> tuple[str, list[dict], bool, str]:
        counters: dict = {}
        started = time.perf_counter()
        usage = None
        try:
            text, calls, truncated, reasoning = self._read_stream(worker, tpl, messages, rnd, counters)
            estimate = max(1, (len(text) + sum(len(call["arguments"]) for call in calls)) // 4)
            usage = runtime_resources.provider_usage(counters, estimate)
            return text, calls, truncated, reasoning
        finally:
            # A failed attempt may already carry a receipt. Charge that attempt
            # before retrying, without estimating output for a missing response.
            accounted = usage if usage is not None else runtime_resources.provider_usage(counters)
            if usage is not None or accounted["receipt"] is not None:
                worker.generation_seconds += time.perf_counter() - started
                runtime_resources.record_round_usage(self, worker, rnd, accounted)
                hard_limit = self._hard_worker_limit(tpl)
                if hard_limit and worker.budget.spent_tokens >= hard_limit:
                    self._hard_stop_worker(worker, "worker", hard_limit)

    def _read_stream(self, worker: WorkerInstance, tpl, messages: list[dict],
                     rnd: int, counters: dict) -> tuple[str, list[dict], bool, str]:
        self._live_outputs[worker.id] = ""
        content: list[str] = []
        thinking: list[str] = []
        pending: dict[int, dict] = {}
        truncated = False

        stop_event = self._stop_events.setdefault(worker.id, threading.Event())
        specs = self._request_tools(tpl, worker)
        self.log.append("round_start", worker_id=worker.id, delivery=worker.delivery, round=rnd,
                        **runtime_resources.request_header_fingerprints(messages, specs))

        for chunk in self._model_stream(worker, messages, specs, stop_event):
            # Capture delivered counters even when cancellation arrives with this frame.
            counters.update(chunk.get("usage") or {})
            self._beat(worker.id)
            if stop_event.is_set():
                # 协作式取消：只能做到"下一个分片到达时停"，在途网络请求没法硬杀
                self.log.append("worker_stop_requested", worker_id=worker.id, round=rnd)
                break
            choices = chunk.get("choices") or []
            if not choices:
                continue
            choice = choices[0]
            delta = choice.get("delta") or {}

            if content_delta := delta.get("content"):
                content.append(content_delta)
                self._live_outputs[worker.id] = (self._live_outputs[worker.id] + content_delta)[-4000:]
                if self.on_delta:
                    self.on_delta(content_delta, False)
            if reasoning_delta := delta.get("reasoning_content"):
                thinking.append(reasoning_delta)
                if self.on_delta:
                    self.on_delta(reasoning_delta, True)

            for tc in delta.get("tool_calls") or []:
                slot = pending.setdefault(int(tc.get("index", 0)),
                                          {"id": "", "name": "", "arguments": ""})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["name"] = fn["name"]
                if fn.get("arguments"):
                    slot["arguments"] += fn["arguments"]

            if choice.get("finish_reason"):
                self.log.append("round_finish", worker_id=worker.id, delivery=worker.delivery, round=rnd,
                                finish_reason=choice["finish_reason"])
                if choice["finish_reason"] == "length":
                    # 被 max_tokens 截断：工具参数可能缺尾巴，不硬执行
                    truncated = True
                    self.log.append("response_truncated", worker_id=worker.id, round=rnd)

        text = "".join(content)
        reasoning = "".join(thinking)
        if reasoning and os.environ.get("FORCHAT_LOG_THINKING") == "1":
            # 整轮 thinking 合并成一条事件（默认关闭），不按 token 落盘
            self.log.append("thinking", worker_id=worker.id, round=rnd,
                            chars=len(reasoning), text=reasoning[:4000])
        if text:
            self.log.append("assistant_message", worker_id=worker.id, delivery=worker.delivery, round=rnd, text=text)
        calls = [pending[i] for i in sorted(pending)]
        return text, calls, truncated, reasoning
    def _model_stream(self, worker, messages, tools, stop_event):
        target = runtime_resources.active_model(self, worker)
        def request():
            if target.stream_factory is not None:
                return target.stream_factory(messages, tools, stop_event)
            return target.provider.stream(target.model, messages, tools)
        if self.request_budget:
            return self.request_budget.run(target, request, stop_event, messages=messages, tools=tools)
        return request()
