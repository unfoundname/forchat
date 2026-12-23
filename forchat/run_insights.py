"""Asynchronous, resumable projections of the actual run journals for the desktop."""
from __future__ import annotations

import json
import threading
import time
from copy import deepcopy
from pathlib import Path

from .atomic_file import write_atomic_text
from .insight_projection import empty_projection, project_event, run_view
from .primitives.store import EventLog, appended_events
from .run_batch import RunBatch
from .run_diagnostics import diagnose
from .run_events import journal_continues
from .run_spend import budget_summary
from .worker_performance import performance, read_template_keys


class RunInsights:
    def __init__(self, manager, sessions):
        self.manager = manager
        self.sessions = sessions
        self._cache = manager.runs_root / ".insights-cache-v2"
        self._states: dict[str, dict] = {}
        self._views: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._index_locks = [threading.Lock() for _ in range(32)]
        self._scanning = False
        self._dirty = False
        self._last_scan = 0.0
        self._errors = 0

    def _request_scan(self):
        """Called under the projection lock; concurrent readers share one background scan."""
        if not self._scanning and time.monotonic() - self._last_scan >= 1:
            self._scanning = True
            threading.Thread(target=self._scan, name="run-insights", daemon=True).start()

    def warm(self):
        with self._lock:
            if not self._last_scan:
                self._request_scan()

    def profiles(self, definition, *, model=None, exclude=None):
        with self._lock:
            self._request_scan()
            states = {key: state for key, state in self._states.items() if key != exclude}
            indexing = self._scanning and (not self._last_scan or self._dirty)
            errors = self._errors
        try:
            templates = performance(states, definition, model)
        except (LookupError, TypeError, ValueError, AttributeError, ArithmeticError):
            # An invalid historical record must not block the launch of unrelated work.
            templates = {}
            errors += 1
        return {"templates": templates, "indexing": indexing, "errors": errors}

    def diagnostics(self, root):
        self.index_run(root)
        with self._lock:
            state = self._states.get(root.name)
            view = self._views.get(root.name)
        if not state or not view:
            return None
        status = view["status"]
        capacity = self.manager.run_capacity(root.name) if status == "running" else None
        result = diagnose(root.name, state, status, time.time(), capacity=capacity)
        if budget := budget_summary(root, result):
            result["budget"] = budget
        return result

    def statuses(self, run_ids: set[str]) -> dict[str, str]:
        if not run_ids:
            return {}
        with self._lock:
            self._request_scan()
            indexed = {key: self._views[key]["status"] for key in run_ids if key in self._views}
        result = {}
        for key in run_ids:
            status = self.manager.scheduled_run_status(key) or indexed.get(key)
            if status:
                result[key] = status
        return result

    def snapshot(self, *, ledger=False) -> dict:
        """File traversal, cache reads and journal decoding never run on an HTTP thread."""
        with self._lock:
            first = not self._last_scan
            self._request_scan()
            rows = [{**view, "hours": self._states[key]["buckets"]} if ledger else view
                    for key, view in self._views.items()]
            indexing, errors = self._scanning and (first or self._dirty), self._errors
        projects = {item["id"]: item["name"] for item in self.sessions.list_projects()}
        owners = {}
        for _, batch in RunBatch(self.manager).records():
            for item in batch["projects"]:
                project = item["id"]
                projects.setdefault(project, project)
                for attempt in item.get("attempts", []):
                    owners[attempt["run_id"]] = (project, item["goal"])
        for session in self.sessions.list_sessions():
            project = session.get("project_id")
            for run_id in session.get("run_ids", []):
                owners[run_id] = (project, session.get("title"))
            for brief in session.get("briefs", []):
                if brief.get("run_id") and brief.get("title"):
                    owners[brief["run_id"]] = (project, brief["title"])
        result = []
        for row in rows:
            project, title = owners.get(row["id"], (None, None))
            status = self.manager.scheduled_run_status(row["id"]) or row["status"]
            result.append({**row, "name": title or row["id"], "status": status,
                           "project_id": project, "project_name": projects.get(project)})
        result.sort(key=lambda r: (r["started_at"] or 0, r["id"]), reverse=True)
        return {"runs": result, "indexing": indexing, "errors": errors}

    def _read_cache(self, path: Path) -> dict:
        try:
            saved = json.loads(path.read_bytes())
            if (isinstance(saved, dict) and saved.keys() == empty_projection().keys()
                    and saved["activity"].get("schema") == empty_projection()["activity"]["schema"]
                    and journal_continues({}, saved["files"], offsets=saved["offsets"])):
                return saved
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
            pass
        return empty_projection()

    def index_run(self, root: Path) -> None:
        # An open run gets priority over a long cold scan, without a second cursor.
        with self._index_locks[hash(root.name) % len(self._index_locks)]:
            self._update(root)

    def _update(self, root: Path) -> None:
        segments = EventLog.journal_snapshot(root)
        files = {key: signature for _, key, signature in segments}
        cache_file = self._cache / (root.name + ".json")
        old = self._states.get(root.name)
        if old is not None and old["files"] == files:
            self._observe_status(root, old)
            return
        if old is None:
            old = self._read_cache(cache_file)
        state = old
        if files != old["files"]:
            with self._lock:
                self._dirty = True
            state = deepcopy(old) if journal_continues(old["files"], files) else empty_projection()
            for path, key, signature in segments:
                if state["files"].get(key) == signature:
                    continue
                for event in appended_events(path, state["offsets"], expected=key, end=signature[0]):
                    project_event(state, event)
            # Do not publish a checkpoint over segments that were removed or replaced during indexing.
            if not journal_continues(files, {key: stamp for _, key, stamp in EventLog.journal_snapshot(root)}):
                return
            if not state["templates"]:
                state["templates"] = read_template_keys(root)
            state["files"] = files
            try:
                write_atomic_text(cache_file, json.dumps(state, ensure_ascii=False, separators=(",", ":")))
            except OSError:
                pass  # read-only histories still have an incremental in-memory projection
        self._observe_status(root, state, run_view(root.name, state))

    def _observe_status(self, root: Path, state: dict, view: dict | None = None) -> None:
        status = self.manager.run_observation(root, state["status"], state["finished"])["status"]
        with self._lock:
            self._states[root.name] = state
            if view is None:
                view = self._views.get(root.name)
            if view is not None and (self._views.get(root.name) is not view or view["status"] != status):
                self._views[root.name] = {**view, "status": status}

    def _scan(self) -> None:
        errors = 0
        try:
            with self._lock:
                known = set(self._views)
            roots = self.manager._iter_runs(None)
            keep = {root.name for root in roots}
            for root in roots:
                try:
                    self.index_run(root)
                except FileNotFoundError:
                    continue  # rotation/deletion after the directory listing
                except OSError:
                    errors += 1
                except (ValueError, TypeError, KeyError, OverflowError):
                    # Forget a malformed derived cache instead of poisoning future passes.
                    with self._lock:
                        self._states.pop(root.name, None)
                        self._views.pop(root.name, None)
                    try:
                        (self._cache / (root.name + ".json")).unlink(missing_ok=True)
                    except OSError:
                        pass
                    errors += 1
            with self._lock:
                # A run may have finished and been indexed since the listing.
                for name in known - keep:
                    self._states.pop(name, None)
                    self._views.pop(name, None)
        except OSError:
            errors += 1
        finally:
            with self._lock:
                self._errors = errors
                self._last_scan = time.monotonic()
                self._scanning = False
                self._dirty = False
