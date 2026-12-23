"""RemoteMixin：叶子 worker 的执行选择（远程队列 / 子进程 / 原地线程）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, cast

from .check_receipt import effective_check_scope, restore_check_receipt
from .environment import LocalDevelopment, ProjectIsolation
from .runtime_host import ExecutionHost
from .runtime_resources import active_model
from .types import Report, Status, WorkerInstance
from .workspace import worker_workspace


class RemoteMixin(ExecutionHost):
    host_bound_tools: frozenset[str] = frozenset()

    def _run_child_worker(self, worker: WorkerInstance, resume: dict | None = None) -> None:
        """叶子 worker：远程队列 > 子进程 > 原地线程。"""
        with self._worker_execution(worker):
            interrupt = self._worker_interrupt_reason(worker)
            if interrupt is None:
                self.log.append("worker_launch_started", worker_id=worker.id, delivery=worker.delivery)
                if worker.parent_id:
                    self._dispatched_parents.add(worker.parent_id)
                if not self._prepare_worker_workspace(worker):
                    return
                interrupt = self._worker_interrupt_reason(worker)
            if interrupt is not None:
                self._finish(worker, interrupt, reported=False)
                return
            tpl = self.wf.workers[worker.template]
            can_transfer = not tpl.can_spawn and self.host_bound_tools.isdisjoint(tpl.tools)
            if can_transfer and self.remote_executor is not None:
                self._run_remote_worker(worker, resume)
            elif can_transfer and self.process_workers:
                self._run_process_worker(worker, resume)
            else:
                self._run_worker(worker, resume, run_hooks=resume is None)

    def _worker_payload(self, worker: WorkerInstance, resume: dict | None = None) -> dict[str, Any]:
        target = active_model(self, worker)
        worktree_binding = getattr(self.worktree_factory, "execution_binding", None)
        template = self.wf.workers[worker.template]
        reader = self.external.get("memory") if "memory" in template.tools else None
        digest = getattr(reader[1], "run_memory_sha256", None) if reader else None
        mounted = {}
        if self.skill_loader is not None:
            for name in template.skills:
                body = self.skill_loader(name)
                if body is not None:
                    mounted[name] = body
        return {
            "workflow": self.wf.to_dict(),
            **({"project_isolation": self.isolation.to_dict()}
               if isinstance(self.isolation, (ProjectIsolation, LocalDevelopment)) else {}),
            "skill_bodies": mounted,
            **({"run_memory_sha256": digest} if digest else {}),
            "base_dir": str(self.wf.base_dir),
            "run_dir": str(self.dir),
            **({"worktree_binding": worktree_binding()} if worktree_binding else {}),
            "model": target.model,
            "service_providers": self.providers.snapshot(),
            **({"worker_route": {"key": target.key, "origin": target.origin}} if target is not self else {}),
            "facts_dir": str(getattr(self, "facts_dir", "")),
            "resume": resume,
            "run_deadline": self.run_deadline,
            "round_limits": dict(self._round_limits),
            "total_tokens": self.total_tokens,
            "worker": {
                "id": worker.id,
                "template": worker.template,
                "task": worker.task,
                "parent_id": worker.parent_id,
                "depth": worker.depth,
                **worker.execution_state(),
            },
        }

    def _mark_killed(self, worker: WorkerInstance) -> None:
        worker.status = "killed"
        worker.report = Report(worker_id=worker.id, status="failed",
                               summary="（被硬中断：子进程已 kill）")
        self.log.append("worker_hard_killed", worker_id=worker.id, delivery=worker.delivery)

    def _apply_remote_result(self, worker: WorkerInstance, data: dict) -> None:
        report = (data.get("report") or {}) if isinstance(data, dict) else None
        state = (data.get("execution") or {}) if isinstance(data, dict) else None
        if not (isinstance(report, dict) and isinstance(state, dict)
                and data.get("worker_id", worker.id) == report.get("worker_id", worker.id) == worker.id
                and all(type(value) is int and value == worker.delivery for value in (
                    data.get("delivery", worker.delivery), state.get("delivery", worker.delivery),
                ))):
            message = "远程或子进程结果的实例或交付轮次与当前任务不一致。"
            worker.report = Report(worker_id=worker.id, status="failed", summary=message, verdict="FAIL")
            self.log.append("worker_error", worker_id=worker.id, delivery=worker.delivery, error=message)
            self._finish(worker, "remote_result_mismatch", reported=False)
            return
        if data.get("status") == "killed":
            self._mark_killed(worker)
            return
        previous_tokens = worker.budget.spent_tokens
        previous_cost = worker.budget.spent_cost_usd
        execution = {key: value for key, value in state.items()
                     if key not in ("check_scope", "dispatch_preflight")}
        worker.restore_execution_state(execution)
        proof = data.get("check_receipt") if data.get("delivery") == worker.delivery else None
        worker.check_receipt = restore_check_receipt(
            worker_workspace(self, worker), effective_check_scope(worker, self.wf.workers[worker.template]), proof,
        )
        worker.checks_passed = True if worker.check_receipt is not None else None
        worker.report = Report.from_dict(report, worker.id)
        worker.status = cast(Status, str(data.get("status") or "failed"))
        tokens = max(0, int(data.get("tokens") or 0) - previous_tokens)
        if tokens:
            if not data.get("execution"):
                worker.budget.charge(tokens=tokens)
            cost = data.get("cost_usd")
            self._charge_total(tokens, max(0.0, cost - previous_cost) if cost is not None else None)
        self._run_hooks(worker, "on_done" if worker.status == "done" else "on_fail")

    def _run_remote_worker(self, worker: WorkerInstance, resume: dict | None = None) -> None:
        """把叶子 worker 投递到共享队列，等远程 agent 回传结果。"""
        if self.remote_executor is None:
            raise RuntimeError("remote_executor 未注入")
        worker.status = "running"
        if resume is None:
            self._run_hooks(worker, "on_start")
        stop_event = self._stop_events.setdefault(worker.id, threading.Event())
        data = self.remote_executor(self._worker_payload(worker, resume), stop_event.is_set)
        if stop_event.is_set():
            self._mark_killed(worker)
            return
        self._apply_remote_result(worker, data)

    def _run_process_worker(self, worker: WorkerInstance, resume: dict | None = None) -> None:
        """在子进程里跑完一个叶子 worker 的完整循环；stop 时 kill 子进程。"""
        worker.status = "running"
        if resume is None:
            self._run_hooks(worker, "on_start")   # 父进程侧跑 hook（子进程里禁用）
        payload = self._worker_payload(worker, resume)
        env = dict(os.environ)
        source_root = str(Path(__file__).resolve().parents[2])
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (source_root, env.get("PYTHONPATH"))))
        if self.spawn_process is None:
            raise RuntimeError("进程 worker 需要装配层注入 spawn_process（forchat.exec.spawn）")
        result_path = self.dir / "workers" / f"{worker.id}.result.json"
        result_path.unlink(missing_ok=True)
        # Native execution is local to this host. Never put that privilege in
        # the payload shared with the remote queue.
        command = [sys.executable, "-m", "forchat.worker_proc"]
        if isinstance(self.isolation, LocalDevelopment):
            command.append("--local-development")
        proc = self.spawn_process(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            scrub=False,
        )
        assert proc.stdin
        proc.stdin.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
        proc.stdin.flush()

        stop_event = self._stop_events.setdefault(worker.id, threading.Event())
        killed = False
        while True:
            if stop_event.is_set():
                proc.kill()
                killed = True
                break
            try:
                proc.wait(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                continue

        stderr = proc.stderr.read() if proc.stderr else ""
        if proc.stderr:
            proc.stderr.close()

        data: dict[str, Any] | None = None
        if result_path.is_file():
            try:
                data = json.loads(result_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = None

        if killed or stop_event.is_set():
            self._mark_killed(worker)
            return
        if data is None:
            worker.status = "failed"
            worker.report = Report(worker_id=worker.id, status="failed",
                                   summary=f"（worker 子进程异常退出 rc={proc.returncode}）")
            self.log.append("worker_error", worker_id=worker.id,
                            error=f"worker_proc rc={proc.returncode} {stderr[-300:]}")
            return
        self._apply_remote_result(worker, data)
