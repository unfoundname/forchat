"""Async bash jobs use the owning Agent's tool executor, grants and delivery receipts."""

from __future__ import annotations

import threading
import time
from contextvars import copy_context
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import uuid4

from .. import subproc
from ..powershell_session import worker_shell, worker_shell_scope
from ..text import clip_text
from ..tool_output import ToolOutput
from .worker_events import project_worker_events

if TYPE_CHECKING:
    from .runtime_tool_pipeline import _Invocation


@dataclass
class Job:
    item: _Invocation
    stop: threading.Event
    started: float

    @property
    def future(self):
        job = self.item.future
        if job is None:
            raise RuntimeError("后台任务尚未提交")
        return job


class WorkerJobs:
    """A command in flight belongs to exactly one Worker delivery, never to a different turn."""

    def __init__(self, agent):
        self.agent = agent
        self.runtime = agent.runtime
        self.worker = agent.worker
        self.active: dict[str, Job] = {}
        self.history: dict[str, dict] = {}

    @property
    def mailbox(self):
        return self.runtime._mailbox(self.worker.id)

    def _event(self, kind, job_id, job, **fields):
        self.runtime.log.append(
            kind,
            worker_id=self.worker.id,
            delivery=self.worker.delivery,
            tool="bash",
            job_id=job_id,
            tool_call_id=job.item.call["id"],
            **fields,
        )

    def start(self, item, perform):
        job_id = "job-" + uuid4().hex[:14]
        job = Job(item, threading.Event(), time.monotonic())
        item.data["job_id"] = job_id
        session = worker_shell()
        snapshot = (session.cwd, session.environment) if session else None

        def stopped():
            return job.stop.is_set() or bool(self.runtime._worker_interrupt_reason(self.worker))

        def execute():
            with (
                subproc.job_cancellation(job.stop),
                worker_shell_scope(stopped, provider=self.agent.bindings.terminal, inherit=snapshot),
            ):
                subproc.check_cancelled()
                return perform()

        pool = self.agent.tool_pool
        command = item.data["arguments"].get("command")
        label = "项目命令"
        if isinstance(command, list) and command:
            from pathlib import PureWindowsPath

            label = PureWindowsPath(str(command[0])).name[:60]
            from re import fullmatch

            for part in command[1:3]:
                if not isinstance(part, str) or not fullmatch(r"[\w.:-]{1,50}", part) or part.startswith("-"):
                    break
                if part in (
                    "run",
                    "test",
                    "build",
                    "install",
                    "package",
                    "dist",
                    "lint",
                    "check",
                    "typecheck",
                ) or part.endswith((".py", ".js", ".mjs", ".cjs")):
                    label += " " + part
                else:
                    break
        self._event("background_started", job_id, job, command=label)
        try:
            item.future = pool.submit(copy_context().run, execute)
        except BaseException:
            self._event("background_finished", job_id, job, status="failed", elapsed=0)
            raise
        self.active[job_id] = job
        self.mailbox.watch(item.future)
        return job_id

    def finished(self):
        return any(job.future.done() for job in self.active.values())

    def _collect(self, job_id):
        from .runtime_tool_pipeline import settle_output

        if job_id in self.history:
            return self.history[job_id]
        job = self.active.pop(job_id)
        item = job.item
        cancelled = job.stop.is_set() or bool(self.runtime._worker_interrupt_reason(self.worker))
        content = settle_output(item)
        receipt = item.receipt
        value = receipt.get("value") or {}
        action = receipt.get("action_result")
        state = (
            "cancelled"
            if cancelled
            else "done"
            if action in ("passed", "expected_negative", "ready")
            else "failed"
        )
        summary = {
            "status": state,
            "exit_code": value.get("exit_code"),
            "action_result": action,
            "tool_execution": receipt.get("tool_execution"),
            "elapsed": round(time.monotonic() - job.started, 3),
        }
        self._event("background_finished", job_id, job, **summary)
        result = {"job_id": job_id, **summary, "output": clip_text(content, 3000, "后台输出")}
        self.history[job_id] = {**result, "output": "已送达。原始输出见命令记录。"}
        return result

    @staticmethod
    def _display(row):
        return f"{row['job_id']} {row['status']}（退出码 {row['exit_code']}）\n{row['output']}"

    def deliver(self):
        """Only the owning driver commits evidence, then journals result mail before model input."""
        for job_id, job in list(self.active.items()):
            if job.future.done():
                row = self._collect(job_id)
                self.runtime._queue_input(self.worker, self._display(row), kind="progress", sender="后台任务")

    def close(self):
        for job in self.active.values():
            if not job.future.done():
                job.stop.set()
                job.future.cancel()
        for job_id in list(self.active):
            self._collect(job_id)

    def _recover_finished(self, ids):
        missing = set(ids) - self.active.keys() - self.history.keys()
        if not missing:
            return
        # Same event projection as the desktop. Historical status is read-only:
        # never recreate a process, a job handle, or fresh acceptance evidence.
        jobs = project_worker_events(self.runtime.log.iter_events()).jobs
        for key in missing:
            job = jobs.get(key)
            if (not job or job["workerId"] != self.worker.id or job["delivery"] > self.worker.delivery
                    or job["state"] == "running"):
                continue
            self.history[key] = {
                "job_id": key, "delivery": job["delivery"], "historical": True,
                "exit_code": job.get("exitCode"), "status": job["state"], "elapsed": job.get("elapsed"),
                "output": f"历史记录（第 {job['delivery']} 轮），没有重新执行。详情见原命令记录。",
            }

    def wait(self, args, deadline, until):
        ids = args.get("job_ids", list(self.active))
        if isinstance(ids, list) and all(isinstance(i, str) for i in ids):
            self._recover_finished(ids)
        if (
            not isinstance(ids, list)
            or not ids
            or not all(isinstance(i, str) and (i in self.active or i in self.history) for i in ids)
        ):
            return "错误：只能查询当前 Worker 自己启动的有效后台任务编号。"
        if type(args.get("cancel", False)) is not bool or (args.get("cancel") and not args.get("job_ids")):
            return "错误：停止时需指定 job_ids 和 cancel=true。"
        if args.get("worker_ids") or args.get("merge"):
            return "错误：等待后台命令请只传 job_ids，子项另用 worker_ids 汇合。"
        targets = list(dict.fromkeys(ids))
        if args.get("cancel"):
            if any(self.history.get(key, {}).get("historical") for key in targets):
                return "错误：已结束的历史任务只能查询，不能取消。"
            for key in targets:
                if (job := self.active.get(key)) and not job.future.done():
                    job.item.data["cancel_requested"] = True
                    job.stop.set()
                    job.future.cancel()
        start = time.monotonic()
        box = self.mailbox
        with self.runtime._waiting_for_children(self.worker):
            while True:
                cursor = box.cursor()
                self.runtime._beat(self.worker.id)
                pending = [i for i in targets if i in self.active and not self.active[i].future.done()]
                if not pending or until == "any" and len(pending) < len(targets):
                    cause = "job"
                    break
                if box.size(urgent_only=True):
                    cause = "message"
                    break
                remaining, _ = self.runtime._wait_time_remaining(self.worker, deadline)
                if remaining <= 0:
                    cause = "stop" if self.runtime._worker_interrupt_reason(self.worker) else "timeout"
                    break
                box.wait(cursor, min(15, remaining))
        results = [self._collect(k) for k in targets if k not in pending]
        lines = [self._display(row) for row in results]
        if pending:
            lines.append("后台仍在运行 " + ", ".join(pending) + "，本次返回原因 " + cause)
        self.runtime.log.append(
            "worker_awakened",
            worker_id=self.worker.id,
            delivery=self.worker.delivery,
            reason=cause,
            elapsed=round(time.monotonic() - start, 3),
            job_ids=targets,
            pending=pending,
        )
        return ToolOutput("\n".join(lines), {"wake": cause, "jobs": results, "pending": pending})
