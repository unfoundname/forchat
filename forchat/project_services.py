"""Live services of a desktop host. Only held process handles and owned previews grant control."""
from __future__ import annotations

import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from threading import Event, Lock, Thread
from uuid import uuid4

import psutil

from .service_processes import Listener, Source, inspect_services

SCAN_SECONDS = 2
LONG_RUNNING_SECONDS = 30 * 60
_LOG = logging.getLogger(__name__)


@dataclass
class _Record:
    live: Listener
    id: str = field(default_factory=lambda: uuid4().hex)
    since: float = field(default_factory=time.time)
    started: float = field(default_factory=time.monotonic)
    stopping: str = ""
    retry_at: float = 0
    error: str = ""

    @property
    def long_running(self):
        return time.monotonic() - self.started >= LONG_RUNNING_SECONDS

    def describe(self):
        return {
            **self.live.describe(), "id": self.id, "since": self.since, "longRunning": self.long_running,
            "ageMinutes": max(0, int((time.monotonic() - self.started) // 60)),
            "stopping": bool(self.stopping), "error": self.error,
        }


class ProjectServices:
    def __init__(self, manager, consoles):
        self.manager = manager
        self.consoles = consoles
        self._guard = Lock()
        self._cycle = Lock()
        self._records = {}
        self._details = {}
        self._runs = {}
        self._recent = defaultdict(lambda: deque(maxlen=6))
        self._error = ""
        self._wake = Event()
        self._closed = Event()
        self._thread = None

    def wake(self):
        with self._guard:
            if self._closed.is_set():
                return
            if self._thread is None:
                self._thread = Thread(target=self._monitor, daemon=True, name="project-services")
                self._thread.start()
            self._wake.set()

    def track_run(self, project, run_id):
        with self._guard:
            self._runs[run_id] = project
        self.wake()

    def inventory(self, projects):
        consoles = self.consoles()
        for project in projects:
            if not project.get("archived") and (group := consoles.get(project["id"])):
                if spaces := group.worker_spaces():
                    project["workerSpaces"] = spaces
                if channels := group.worker_terminals():
                    project["workerTerminals"] = channels
        # Restored runs and imported batches can acquire their project link after launch.
        with self.manager._lock:
            running = self.manager._running.copy()
        added = False
        with self._guard:
            by_project = defaultdict(list)
            for item in self._records.values():
                by_project[item.live.source.project].append(item)
            for project in projects:
                key = project["id"]
                if project.get("archived"):
                    continue
                if running:
                    for run in project.get("runs", ()):
                        rid = run.get("id")
                        if rid in running and rid not in self._runs:
                            self._runs[rid] = key
                            added = True
                if by_project.get(key) or self._recent.get(key):
                    project["serviceStatus"] = self._view(key, by_project[key])
        if added:
            self.wake()

    def _view(self, project, rows, space=None):
        return {
            "services": [item.describe() for item in rows if not space or item.live.source.space == space],
            "recent": [row for row in self._recent.get(project, ()) if not space or row.get("space") == space],
            "error": self._error,
            "longMinutes": LONG_RUNNING_SECONDS // 60,
        }

    def view(self, project, channels=(), space=None):
        with self._guard:
            for row in channels:
                pid, children = self._details.get(row["id"], (None, []))
                row["children"] = children if pid and pid == row["pid"] else []
            items = [v for v in self._records.values() if v.live.source.project == project]
            return {"serviceStatus": self._view(project, items, space)}

    def _sources(self, consoles):
        sources = [src for group in consoles.values() for src in group.sources()]
        if previews := getattr(self.manager, "project_previews", None):
            sources.extend(previews.services())
        with self._guard:
            runs = self._runs.copy()
        if runs:
            with self.manager._lock:
                active = {rid: self.manager._runtimes.get(rid) for rid in runs}
            for rid, runtime in active.items():
                if runtime is None:
                    with self._guard:
                        self._runs.pop(rid, None)
                elif owner := getattr(runtime, "previews", None):
                    for kind, worker, proc, space, url in owner.service_processes():
                        group = consoles.get(runs[rid])
                        channel = space if group and space and group.owns_process(space, proc) else None
                        sources.append(Source(runs[rid], kind, worker, proc, run=rid,
                                              space=space, url=url, channel=channel))
        return sources

    def _sample(self, consoles):
        listeners, details = inspect_services(self._sources(consoles))
        now = time.monotonic()
        with self._guard:
            current = {}
            for live in listeners:
                item = self._records.get(live.key) or _Record(live)
                item.live = live
                if item.stopping and now >= item.retry_at:
                    item.error = "停止后仍在监听，请核对当前服务。"
                    item.stopping = ""
                current[live.key] = item
            for key in self._records.keys() - current.keys():
                item = self._records[key]
                src = item.live.source
                ports = sorted({p["port"] for m in item.live.members for p in m["ports"]})
                self._recent[src.project].appendleft({
                    "owner": src.name, "ports": ports, "at": time.time(), "space": src.space,
                    "reason": item.stopping or "监听结束",
                })
            self._records, self._details = current, details
            self._error = ""
        return list(current.values())

    def _stop(self, item, consoles):
        source = item.live.source
        if source.kind == "version":
            self.manager.project_previews.stop_service(source)
        else:
            group = consoles.get(source.project)
            if not group or not source.channel:
                raise ValueError("服务已退出或由工作流管理。")
            group.stop_service(item.live)
        with self._guard:
            item.stopping, item.retry_at, item.error = "手动停止", time.monotonic() + 8, ""

    def perform(self, project, data):
        action, ids = data.get("action"), data.get("ids")
        if (set(data) != {"action", "ids"} or action not in ("stop", "stopLong")
                or not isinstance(ids, list) or not ids or not all(isinstance(key, str) for key in ids)
                or len(set(ids)) != len(ids) or action == "stop" and len(ids) != 1):
            raise ValueError("请选择当前项目中的服务。")
        with self._cycle:
            consoles = self.consoles()
            try:
                rows = self._sample(consoles)
            except psutil.Error as exc:
                raise RuntimeError("无法核对服务，未执行操作。") from exc
            targets = [row for row in rows if row.live.source.project == project and row.id in ids]
            if (len(targets) != len(ids) or any(t.stopping or t.live.source.kind in ("worker", "run")
                                              for t in targets)):
                raise ValueError("服务已退出、已重新启动或由工作流管理。")
            if action == "stopLong" and any(not t.long_running or t.live.stops_shell for t in targets):
                raise ValueError("只能批量停止已标记的服务，终端自身的监听须单独处理。")
            for item in targets:
                if item.live.stops_shell and any(
                    s.live.source.process is item.live.source.process and s.id not in ids for s in rows
                ):
                    raise ValueError("结束此 PowerShell 会影响其他服务，请先分别停止同一终端中的服务。")
            for item in targets:
                self._stop(item, consoles)
        self.wake()
        return self.view(project)

    def _monitor(self):
        while not self._closed.is_set():
            self._wake.wait(SCAN_SECONDS)
            self._wake.clear()
            if self._closed.is_set():
                break
            try:
                with self._cycle:
                    consoles = self.consoles()
                    self._sample(consoles)
            except Exception:
                with self._guard:
                    first = not self._error
                    self._error = "无法核对服务，暂时保留上次记录并重试。"
                if first:
                    _LOG.exception("project service inspection failed")
            for group in self.consoles().values():
                with group.changed:
                    group.notify()

    def release(self, project):
        with self._cycle:
            if previews := getattr(self.manager, "project_previews", None):
                previews.release(project)
            with self._guard:
                self._records = {k: v for k, v in self._records.items() if v.live.source.project != project}
                self._recent.pop(project, None)
        self.wake()

    def close(self):
        self._closed.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=4)
