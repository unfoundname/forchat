"""Long-lived trigger agent: one persistent inbox, many optional workflows."""
from __future__ import annotations

import queue
import sqlite3
import threading
import time
from collections import deque
from typing import Any, Callable

from .plugin_registry import PluginRegistry
from .trigger_rules import TriggerBackpressure as TriggerBackpressure
from .trigger_rules import rule_goal
from .trigger_store import TriggerStore


class TriggerService:
    """One fixed 'pet' agent that drains durable trigger events.

    The queue is only a wake-up fast path. The store remains the source of
    truth, so a restart can continue from queued events.
    """

    def __init__(
        self,
        store: TriggerStore,
        start_run: Callable[[str, str], dict[str, Any]] | None = None,
        registry: PluginRegistry | None = None,
        max_concurrency: int = 4,
        max_pending_per_plugin: int = 100,
        *,
        start_rule: Callable[[str | None, str, dict, str], dict] | None = None,
        workflow_exists: Callable[[str], bool] | None = None,
        run_statuses: Callable[[set[str]], dict[str, str]] | None = None,
    ) -> None:
        self.store = store
        self.start_run = start_run
        self.start_rule = start_rule
        self.workflow_exists = workflow_exists
        self.run_statuses = run_statuses
        self.registry = registry or PluginRegistry()
        self.max_pending_per_plugin = max(1, int(max_pending_per_plugin))
        self._wake: queue.Queue[str] = queue.Queue()
        self._stopped = threading.Event()
        self._latencies: deque[float] = deque(maxlen=2000)
        self._metrics_lock = threading.Lock()
        self._dispatch_lock = threading.Lock()
        self._last_plugin: str | None = None
        self._active_plugins: set[str] = set()
        self._apply_grants()
        self._threads = [
            threading.Thread(target=self._loop, args=(index == 0,), name=f"trigger-agent-{index}", daemon=True)
            for index in range(max(1, max_concurrency))
        ]
        for thread in self._threads:
            thread.start()

    def _apply_grants(self) -> None:
        from .plugin_runtime import ensure_started
        ensure_started(self.store)

    def save_rule(self, payload, rule_id=None):
        return self.store.save_rule(payload, rule_id, self.workflow_exists)

    def ingest(self, plugin_id: str, payload: dict[str, Any], *, hook_id=None, hook_key="") -> tuple[dict[str, Any], bool]:
        if not hook_id and plugin_id.startswith(("timer:", "hook:")):
            raise ValueError("保留的触发来源")
        limit = self.max_pending_per_plugin
        if hook_id is not None:
            event, duplicate = self.store.bind_event(hook_id, "webhook", payload, hook_key, limit)
        elif "rule_id" in payload:
            if plugin_id != "browser" or not isinstance(payload["rule_id"], str):
                raise ValueError("无效的浏览器规则")
            event, duplicate = self.store.bind_event(payload["rule_id"], "browser", payload, limit=limit)
        else:
            event, duplicate = self.store.ingest(plugin_id, payload, limit=limit)
        if not duplicate and event.get("status") == "queued":
            # Direct fixed tasks and pet inbox events both return immediately.
            # The agent thread dispatches direct workflow starts off the HTTP path.
            self._wake.put(event["id"])
        return event, duplicate

    def approve(self, event_id: str) -> dict[str, Any] | None:
        event = self.store.approve(event_id)
        if event:
            self._wake.put(event_id)
        return event

    def _loop(self, tick_clock: bool) -> None:
        next_check = 0.0
        next_recovery = 0.0
        while not self._stopped.is_set():
            if tick_clock and time.monotonic() >= next_check:
                try:
                    if time.monotonic() >= next_recovery:
                        self.store.recover_bound_events()
                        next_recovery = time.monotonic() + 30
                    for event in self.store.enqueue_due():
                        self._wake.put(event["id"])
                except sqlite3.OperationalError:
                    # The due timestamp stays in the transaction for the next tick.
                    pass
                next_check = time.monotonic() + 1
            try:
                self._wake.get(timeout=0.5)
            except queue.Empty:
                pass
            while not self._stopped.is_set():
                if tick_clock and time.monotonic() >= next_check:
                    break
                event = self._claim_fair()
                if event is None:
                    break
                self.store.mark_agent("working", event["id"])
                try:
                    self._process(event)
                finally:
                    with self._dispatch_lock:
                        self._active_plugins.discard(event["plugin_id"])
                    self._wake.put("")

    def _claim_fair(self) -> dict[str, Any] | None:
        with self._dispatch_lock:
            plugins = [plugin for plugin in self.store.queued_plugins()
                       if plugin not in self._active_plugins]
            if not plugins:
                return None
            if self._last_plugin in plugins:
                index = (plugins.index(self._last_plugin) + 1) % len(plugins)
            else:
                index = 0
            for offset in range(len(plugins)):
                plugin = plugins[(index + offset) % len(plugins)]
                event = self.store.claim_next(plugin)
                if event is not None:
                    self._last_plugin = plugin
                    self._active_plugins.add(plugin)
                    return event
            return None

    def _process(self, event: dict[str, Any]) -> None:
        payload = event.get("payload") or {}
        rule = event.get("binding")
        workflow = rule["workflow"] if rule else str(payload.get("workflow") or "").strip()
        run_id = None
        started = time.perf_counter()
        try:
            if workflow or (rule and rule["action"] == "dot"):
                goal = rule_goal(rule, payload) if rule else str(payload.get("goal") or payload.get("text") or payload.get("selection") or "")
                if rule and self.start_rule:
                    started_run = self.start_rule(workflow or None, goal, payload, event["id"])
                elif workflow and self.start_run:
                    started_run = self.start_run(workflow, goal)
                else:
                    raise RuntimeError("执行服务未连接")
                run_id = started_run["id"]
                if not run_id:
                    raise RuntimeError("执行服务未返回运行编号")
                result: Any = {"accepted": True, "agent": self.store.agent()["name"],
                               "workflow": workflow, "run_id": run_id}
                if started_run.get("session_id"):
                    result["session_id"] = started_run["session_id"]
            else:
                result = {
                    "accepted": True,
                    "agent": self.store.agent()["name"],
                    "event_id": event["id"],
                    "status": "inbox",
                }
            self.store.finish(event["id"], "done", result, run_id)
        except Exception as exc:  # noqa: BLE001
            self.store.finish(event["id"], "failed", {"error": str(exc)[:240]})
        finally:
            with self._metrics_lock:
                self._latencies.append((time.perf_counter() - started) * 1000)

    def shutdown(self, wait: bool = False) -> None:
        self._stopped.set()
        self._wake.put("")
        if wait:
            for thread in self._threads:
                thread.join()

    def metrics_text(self) -> str:
        with self._metrics_lock:
            latencies = list(self._latencies)
        average = sum(latencies) / len(latencies) if latencies else 0.0
        maximum = max(latencies) if latencies else 0.0
        return self.store.metrics_text() + (
            "# HELP forchat_trigger_queue_depth Wake-up queue depth.\n"
            "# TYPE forchat_trigger_queue_depth gauge\n"
            f"forchat_trigger_queue_depth {self._wake.qsize()}\n"
            "# HELP forchat_trigger_processing_ms Average trigger processing latency.\n"
            "# TYPE forchat_trigger_processing_ms gauge\n"
            f"forchat_trigger_processing_ms {average:.3f}\n"
            "# HELP forchat_trigger_processing_max_ms Maximum trigger processing latency.\n"
            "# TYPE forchat_trigger_processing_max_ms gauge\n"
            f"forchat_trigger_processing_max_ms {maximum:.3f}\n"
        )
