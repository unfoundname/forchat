"""Compact project navigation and delivery cards for the desktop workbench."""
from __future__ import annotations

import json
from contextlib import closing
from functools import lru_cache
from math import isfinite
from pathlib import Path
from threading import Lock
from time import monotonic

from .primitives.store import EventLog
from .project_retry import annotate_project_runs
from .run_batch import RunBatch, _run_view
from .run_events import journal_manifest
from .run_history import recorded_run_status
from .session_store import DOT_SESSION


class _FinishedAttempt:
    """Small UI cache. A release check from the CLI never consults this view."""
    def __init__(self):
        self.lock = Lock()
        self.revision = None
        self.view = None
        self.inputs = set()
        self.receipt_key = None
        self.result = None
        self.checked_at = 0.0

    def read(self, directory, status, publication):
        with self.lock:
            journal = journal_manifest(EventLog.segment_paths(directory))
            if self.revision != journal:
                self.view = _run_view(directory)
                self.inputs = set()
                for row in self.view.workers.values():
                    state = ((row["created"] or {}).get("dispatch_preflight") or {}).get("check_receipt_state") or {}
                    self.inputs.update(state.get("candidate_files", {}))
                    self.inputs.update(state.get("baseline_files", []))
                    for check in state.get("checks", []):
                        self.inputs.update([check["script"], check.get("cwd") or "."])
                self.revision = journal
                self.result = None
            inputs = ()
            if publication and status == "done":
                workspace = (directory / "workspace").resolve()
                paths = self.inputs | {publication["manifest"]}
                inputs = tuple(_file_revision(workspace, path) for path in sorted(paths))
            key = (status, publication, inputs)
            now = monotonic()
            # Occasional revalidation also catches externally preserved timestamps.
            if self.result is None or key != self.receipt_key or inputs and now - self.checked_at >= 60:
                self.result = RunBatch.terminal_result(directory, status, publication, self.view)
                self.receipt_key, self.checked_at = key, now
            return self.result


def _file_revision(workspace: Path, relative: str):
    try:
        path = (workspace / relative).resolve()
        if path.is_relative_to(workspace):
            st = path.stat()
            return (path, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    except (OSError, RuntimeError, ValueError):
        pass
    return None


@lru_cache(maxsize=48)
def _finished_attempt(directory):
    return _FinishedAttempt()


def _desktop_result(directory, status, publication):
    root = directory.resolve()
    return _finished_attempt(root).read(root, status, publication)


def _activity(status, fallback, attempt=None):
    if attempt:
        if error := attempt.get("error"):
            return error
        if proof := attempt.get("proof"):
            return f"已核对 {len(proof['files'])} 个文件 · {proof['manifest']}"
    if task := status.get("current_task"):
        return task
    report = status.get("last_report") or {}
    return (report.get("summary") if isinstance(report, dict) else "") or fallback


def _delivery_metadata(status):
    return {key: status[key] for key in ("finalReport", "outcome", "outcomeDetail","balanceCheckpoint","networkCheckpoint") if status.get(key)}


def _session(item):
    result = {"id": item["id"], "title": item["title"],
              "runIds": item.get("run_ids", []), "workflowId": item.get("workflow_id"),
              "createdAt": item.get("created_at"),
              "archived": item.get("visibility") == "archived",
              "accessMode": item.get("access_mode", "workspace"), "updatedAt": item.get("updated_at", 0)}
    if item.get("source"):
        result["source"] = item["source"]
    if item.get("draftVersion"):
        result["draftVersion"] = item["draftVersion"]
    return result


@lru_cache(maxsize=512)
def _workflow_id(file_revision):
    try:
        snapshot = json.loads(file_revision[0].read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    name = snapshot.get("name") if isinstance(snapshot, dict) else None
    return name.strip() if isinstance(name, str) and name.strip() else None


def _run_history(runs_root: Path, run_id: str):
    """Read the workflow frozen for this run and its earliest persisted timestamp."""
    try:
        directory = (runs_root / run_id).resolve()
    except (OSError, RuntimeError, ValueError):
        return None, None
    if directory.parent != runs_root or directory.name != run_id:
        return None, None
    revision = _file_revision(directory, "workflow.json")
    workflow_id = _workflow_id(revision) if revision else None
    with closing(EventLog.iter_existing(directory)) as events:
        for event in events:
            ts = event.get("ts") if isinstance(event, dict) else None
            if type(ts) in (int, float) and ts > 0 and isfinite(ts):
                return workflow_id, ts
    return workflow_id, None


def workspace_snapshot(store, manager):
    runs_root = manager.runs_root.resolve()

    @lru_cache(maxsize=256)
    def history(run_id):
        return _run_history(runs_root, run_id)

    @lru_cache(maxsize=256)  # shared by session and batch cards for this request only
    def lookup(run_id):
        scheduled = manager._queued_state(run_id)
        if scheduled:
            with manager._lock:
                runtime = manager._runtimes.get(run_id)
            task = None
            if scheduled == "running" and runtime:
                with runtime._lock:
                    if runtime.paused:
                        scheduled = "paused"
                    else:
                        task = next((w.task for w in reversed(runtime.workers.values())
                                     if w.status == "running" and w.task), None)
            return {"status": scheduled, "alive": scheduled != "cancelled", "current_task": task}
        return manager.status(run_id, include_report=True)

    projects = {item["id"]: {"id": item["id"], "name": item["name"], "sessions": [], "runs": [],
                             "createdAt": item.get("created_at"),
                             "archived": bool(item.get("archived")), "pinned": bool(item.get("pinned"))}
                for item in store.list_projects()}
    dot = None
    records = {}
    for item in store.list_sessions():
        session = _session(item)
        if item["id"] == DOT_SESSION:
            dot = session
            continue
        project = projects.setdefault(item["project_id"], {
            "id": item["project_id"], "name": item["project_name"], "sessions": [], "runs": []})
        project["sessions"].append(session)
        briefs = {b.get("run_id"): b for b in item.get("briefs", [])}
        for run_id in reversed(session["runIds"]):
            key = (project["id"], run_id)
            if key in records:
                continue
            status = lookup(run_id) or {}
            brief = briefs.get(run_id, {})
            workflow_id, started_at = history(run_id)
            record = {"id": run_id, "status": recorded_run_status(status),
                      "task": _activity(status, brief.get("title") or item["title"]), "sessionId": item["id"],
                      "workflowId": workflow_id, "startedAt": started_at,
                      "order": started_at or brief.get("created_at") or item.get("created_at", 0)}
            if isinstance(brief.get("title"), str) and brief["title"].strip():
                record["title"] = brief["title"]
            record.update(_delivery_metadata(status))
            records[key] = record
            project["runs"].append(record)
    batches = RunBatch(manager, terminal_result=_desktop_result, read_status=lookup)
    groups = []
    if batches.root.is_dir():
        for path, saved in batches.records():
            try:
                batch = batches.status_record(saved)
            except (OSError, ValueError):
                continue
            cards = []
            for item in batch["projects"]:
                project = projects.setdefault(item["id"], {
                    "id": item["id"], "name": item["id"], "sessions": [], "runs": []})
                for attempt in reversed(item.get("attempts", [])):
                    run_id = attempt["run_id"]
                    key = (project["id"], run_id)
                    record = records.get(key)
                    if record is None:
                        workflow_id, started_at = history(run_id)
                        record = {"id": run_id, "order": started_at or path.stat().st_mtime, "sessionId": None,
                                  "workflowId": workflow_id, "startedAt": started_at}
                        project["runs"].append(record)
                        records[key] = record
                    record["workflowId"] = record["workflowId"] or batch["workflow"]
                    status = lookup(run_id) or {}
                    record.update(_delivery_metadata(status))
                    record.update(status=attempt["status"], task=_activity(status, item["goal"], attempt),
                                  hasManifest=bool(attempt.get("proof")), canRetry=batches.can_retry(item, run_id),
                                  retryUsesFrozenBatch=True)
                    if attempt.get("error"):
                        record["failureReason"] = attempt["error"]
                    if attempt.get("retry_of"):
                        record["retryOf"] = attempt["retry_of"]
                cards.append({"projectId": project["id"], "runId": item.get("run_id"),
                              "outcome": records.get((project["id"], item.get("run_id")), {}).get("outcome"),
                              "status": item["status"], "hasManifest": bool(item.get("proof")),
                              "task": records.get((project["id"], item.get("run_id")), {}).get("task")
                              or item.get("error") or item["goal"]})
            groups.append({"id": batch["id"], "workflow": batch["workflow"], "cards": cards})
    for project in projects.values():
        project["runs"].sort(key=lambda r: r["order"], reverse=True)
    return {"projects": list(projects.values()), "dot": dot, "batches": groups}


def workspace_inventory(sessions, manager, tasks):
    """Include persistent version, queue and maintenance links in the workbench response."""
    workspace = workspace_snapshot(sessions, manager)
    workspace["capabilities"] = {"manageNavigation": True, "pluginCatalog": True, "settings": True,
                                 "sessionDrafts": True, "discussion": True, "sessionAgent": True,
                                 "savedWork": True, "projectQueue": True, "submitDraft": True, "gitPatch": True,
                                 "humanReview": True, "workLinks": True, "projectPreviews": True, "targetedInput": True}
    deployment = getattr(tasks, "deployment", None)
    for project in workspace["projects"]:
        if deployment and (activity := deployment.activity(project["id"])):
            project["remoteActivity"] = activity
        tasks.work.annotate_turns(project)
        if binding := tasks.binding(project["id"]):
            project["maintenance"] = {
                "sourceBound": bool(binding.get("source")),
                "acceptedRunId": binding.get("accepted_run_id"),
                "activeRunId": binding.get("active_run_id"),
                "lastRejection": binding.get("last_rejection"),
            }
            annotate_project_runs(tasks, project, binding)
            tasks.work.annotate(project)
    return workspace
