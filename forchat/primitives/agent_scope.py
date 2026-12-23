"""The scoped extension protocol. Only detached data crosses the Agent boundary."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from functools import cached_property
from threading import Lock
from uuid import uuid4

from ..secrets_runtime import redact_secrets
from .runtime_resources import active_model


def services_for(runtime, worker):
    providers = runtime.providers
    if hasattr(providers, "for_worker"):
        return providers.for_worker(runtime.wf.name, worker.template)
    return providers


class ExtensionError(RuntimeError):
    """An invalid or unavailable extension must fail its own activation only."""


def _copy(value):
    return json.loads(redact_secrets(json.dumps(value, ensure_ascii=False, allow_nan=False)))


class Instance:
    """One service instance per activation, also retired when its provider is stopped."""

    def __init__(self, binding, scope, stopped):
        self.binding = binding
        self.stopped = stopped
        self._lock = Lock()
        self._detach = None
        self._released = False
        self._handler = None
        try:
            self._handler = binding(_copy(scope))
            if not callable(self._handler):
                raise ValueError("工厂必须返回可调用实例")
            self._detach = binding.watch(self.close)
        except Exception as exc:
            self.close()
            raise ExtensionError(
                f"{binding.service}:{binding.provider} 初始化失败，{type(exc).__name__}"
            ) from exc

    def __call__(self, event):
        ref = self.binding
        try:
            ref.check()
            if self._released or not callable(self._handler):
                raise ValueError("作用域已释放")
            invoke = getattr(self._handler, "invoke_with_cancel", None)
            data = _copy(event)
            result = invoke(data, self.stopped) if callable(invoke) else self._handler(data)
            ref.check()
            return _copy(result)
        except Exception as exc:
            raise ExtensionError(f"{ref.service}:{ref.provider} 调用失败，{type(exc).__name__}") from exc

    def close(self):
        with self._lock:
            if self._released:
                return
            self._released = True
        if self._detach:
            self._detach()
        if callable(cleanup := getattr(self._handler, "close", None)):
            try:
                cleanup()
            except Exception as exc:
                raise ExtensionError(f"{self.binding.provider} 清理失败，{type(exc).__name__}") from exc


class AgentScope(ExitStack):
    def __init__(self, runtime, worker, tpl, resume):
        super().__init__()
        from .runtime_background import WorkerJobs

        self.runtime, self.worker = runtime, worker
        self.jobs = WorkerJobs(self)
        self.round = 0
        try:
            self.parallelism = max(1, min(16, int(os.environ.get("FORCHAT_TOOL_CONCURRENCY", "4"))))
        except ValueError:
            self.parallelism = 4
        self._announced = False
        self.bindings = services_for(runtime, worker)
        self.info: dict = {
            "scope_id": uuid4().hex,
            "run_id": runtime.dir.name,
            "workflow": runtime.wf.name,
            "worker_id": worker.id,
            "delivery": worker.delivery,
            "template": tpl.name,
            "task": worker.task,
            "resumed": resume is not None,
            "tools": [spec["function"]["name"] for spec in runtime._request_tools(tpl, worker)],
        }

    @cached_property
    def tool_pool(self):
        return self.enter_context(ThreadPoolExecutor(max_workers=self.parallelism, thread_name_prefix="tool"))

    def open(self, binding):
        handler = Instance(
            binding, self.info, lambda: bool(self.runtime._worker_interrupt_reason(self.worker))
        )
        self.callback(handler.close)
        return handler

    def __enter__(self):
        try:
            target = active_model(self.runtime, self.worker)
            if callable(session := getattr(target.provider, "worker_session", None)):
                try:
                    self.enter_context(session())
                except Exception as exc:
                    raise ExtensionError(f"初始化模型会话失败，{type(exc).__name__}") from exc
            self.loop = self.open(self.bindings.agent_loop)
            self.pipeline = tuple(self.open(ref) for ref in self.bindings.tool_pipeline)
            self.runtime.log.append(
                "worker_services_bound",
                worker_id=self.worker.id,
                delivery=self.worker.delivery,
                scope_id=self.info["scope_id"],
                bindings=self.bindings.snapshot(),
                tools=self.info["tools"],
            )
            if "run_checks" in self.info["tools"] and (media := getattr(self.runtime,"test_media",None)):
                self.enter_context(media.worker(self.worker.id,self.worker.delivery,self.info["scope_id"]))
            self._announced = True
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc):
        complete = False
        try:
            try:
                self.jobs.close()
            finally:
                outcome = super().__exit__(*exc)
            complete = True
            return outcome
        finally:
            if self._announced:
                self._announced = False
                self.runtime.log.append(
                    "worker_services_released",
                    worker_id=self.worker.id,
                    delivery=self.worker.delivery,
                    scope_id=self.info["scope_id"],
                    clean=complete,
                )

    def decide(self, kind, **payload):
        decision = self.loop({"kind": kind, "round": self.round, **payload})
        if not isinstance(decision, dict):
            raise ExtensionError("循环应返回一个动作")
        op = decision.get("op")
        allowed = {"execute", "stop"} if kind == "proposal" else {"model", "tool", "stop"}
        if not isinstance(op, str) or op not in allowed:
            raise ExtensionError("当前阶段不允许此循环动作")
        if op == "tool":
            if (
                set(decision) != {"op", "name", "arguments"}
                or not isinstance(decision["name"], str)
                or not isinstance(decision["arguments"], dict)
            ):
                raise ExtensionError("工具动作需要名称和参数对象")
        elif decision.keys() != {"op"}:
            raise ExtensionError("循环动作含多余字段")
        return decision
