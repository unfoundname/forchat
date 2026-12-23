"""Project work is the user's requirement, from a saved proposal through execution."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from threading import Lock
from time import time
from uuid import uuid4

from .project_conversation_json import SessionThinking
from .project_submission import submit_task
from .project_task_draft import project_task_draft
from .project_task_input import (
    task_base_mode,
    task_card_fields,
    task_source_attachments,
    task_source_messages,
    validated_attachment_ids,
)
from .project_task_workflow import load_project_task_workflow, run_part, workflow_digest


class WorkConflict(ValueError):
    """The caller has an older view of this work."""


def _base(payload):
    mode = task_base_mode(payload)
    base = payload.get("baseRunId")
    if "baseRunId" not in payload or (base is not None and (not isinstance(base, str) or not 0 < len(base) <= 120)):
        raise ValueError("请指定起始版本")
    return {"baseRunId": base, **({"baseMode": mode} if mode else {})}


def _public(work, *, session=True):
    hidden = {"directory", "workflowSha256", "receipt"}
    if not session:
        hidden.add("reasoning")
    return {key: value for key, value in work.items() if key not in hidden}


def _lookup(state, data):
    identity = data.get("workId")
    work = state.get("work", {}).get(identity) if isinstance(identity, str) else None
    if not work:
        raise LookupError("此项目没有这条需求")
    if type(data.get("revision")) is not int or data["revision"] != work["revision"]:
        raise WorkConflict("提议已经变化，请核对最新内容")
    return work


class ProjectWork:
    def __init__(self, tasks, write):
        self.tasks = tasks
        self.write = write
        self._preparing: dict[tuple[str, str], SessionThinking] = {}
        self._intake_lock = Lock()

    def _state(self, pid):
        return self.tasks._state(self.tasks._directory(pid)) or {}

    @contextmanager
    def _transaction(self, pid):
        directory = self.tasks._directory(pid)
        with self.tasks._transaction(directory):
            state = self._state(pid)
            if not state or self.tasks._project(pid).get("archived"):
                raise ValueError("项目未绑定或已经归档")
            before = deepcopy(state)
            yield state
            if state == before:
                return
            state["workRevision"] = state.get("workRevision", 0) + 1
            self.write(directory / "binding.json", state)

    def _definition(self, work):
        _, definition = load_project_task_workflow(self.tasks.manager, work["workflow"]["id"])
        definition = run_part(definition, work.get("partId"))[0]
        work["workflow"] = {**work["workflow"], "version": definition.to_dict().get("version", 1)}
        return workflow_digest(definition)

    def _validate(self, pid, state, work):
        source, base = work["source"], work["base"]
        session = self.tasks.sessions.get(source["sessionId"], materialize_messages=False)
        if not session or session["project_id"] != pid or session.get("visibility") == "archived":
            raise ValueError("提议的来源会话不可用")
        self._validate_links(pid, state, work)
        turns = task_source_messages(session, source["messageId"])
        validated_attachment_ids(task_source_attachments(turns), source["attachmentIds"])
        if base.get("baseMode"):
            if not state.get("source"):
                raise ValueError("项目未绑定工作目录")
            if work.get("directory") and work["directory"] != state["source"]:
                raise WorkConflict("工作目录已变化，请重新选择起点")
            work["directory"] = state["source"]
        elif base["baseRunId"] is not None:
            if not any(v["run_id"] == base["baseRunId"] for v in self.tasks._version_history(
                    self.tasks._directory(pid), state)):
                raise ValueError("此项目没有指定的已验版本")

    def _validate_links(self, pid, state, work):
        if "revisionOf" not in work and "parentWork" not in work:
            return
        if "parentWork" in work and "revisionOf" in work:
            raise ValueError("一次提交只能指定修改来源或上级需求")
        parent = work.get("parentWork", {})
        if not isinstance(parent, dict) or ("parentWork" in work and set(parent) != {"runId","workerId","delivery"}):
            raise ValueError("请核对上级需求的运行、实例和轮次")
        rid = work.get("revisionOf", parent.get("runId"))
        source = self.tasks.sessions.session_for_run(rid) if isinstance(rid, str) else None
        if not source or source["project_id"] != pid:
            raise LookupError("本项目没有这条来源运行")
        if parent:
            graph = self.tasks.manager.graph(rid, timeline=True) or {}
            row = next((n for n in graph.get("nodes", []) if n["id"] == parent["workerId"]), None)
            if (not row or not row.get("workId") or row.get("reviewOf") or row.get("replacedBy") or type(parent["delivery"]) is not int
                    or row.get("delivery", 1) != parent["delivery"]):
                raise WorkConflict("上级需求已变化或不承担实现，请核对后重新选择")

    def record(self, pid, request, proposal, links=None, *, auto_base=None):
        source = {"sessionId": request["sessionId"], "messageId": request["messageId"],
                  "attachmentIds": proposal.get("source", {}).get("attachmentIds", [])}
        with self._transaction(pid) as state:
            records = state.setdefault("work", {})
            prior = next((w for w in records.values() if w["source"]["sessionId"] == source["sessionId"]
                          and w["source"]["messageId"] == source["messageId"]), None)
            if prior and prior["status"] not in ("needs_input", "cancelled", "blocked"):
                return _public(prior)
            work = {k: proposal[k] for k in ("status", "question", "workflow", "title", "requirements",
                                             "acceptance", "excludedOriginals", "reasoning", "sessionPlan") if k in proposal}
            work.update(links or {})
            if auto_base is not None:
                work["autoBase"] = auto_base
            work.update(id=prior["id"] if prior else "work-" + uuid4().hex, source=source, base=_base(request),
                        revision=prior["revision"] + 1 if prior else 1, createdAt=time())
            if "partId" in request:
                work["partId"] = request["partId"]
            self._validate(pid, state, work)
            if "sessionPlan" in proposal:
                session = self.tasks.sessions.get(source["sessionId"], materialize_messages=False)
                if not session or session.get("workflow_id") != proposal.get("selectedWorkflow"):
                    raise WorkConflict("会话选中的工作流已变更，请重新确认。")
                task_source_messages(session, source["messageId"], require_latest=True)
            work["workflowSha256"] = self._definition(work)
            if proposal.get("workflowSha256", work["workflowSha256"]) != work["workflowSha256"]:
                raise WorkConflict("会话查阅期间工作流已变化，请重新派工。")
            records[work["id"]] = work
            return _public(work)

    def list(self, pid, sid=None):
        state = self._state(pid)
        return [_public(w, session=sid is not None) for w in state.get("work", {}).values()
                if sid is None or w["source"]["sessionId"] == sid]

    def session_records(self, pid, sid, messages):
        """Attach live text only to the matching message in this response snapshot."""
        with self._intake_lock:
            active = {mid: buffer for (owner, mid), buffer in self._preparing.items() if owner == sid}
        for message in messages:
            if message.get("pendingWork") and (buffer := active.get(message["id"])):
                if text := buffer.text(streaming=True):
                    message["workReasoning"] = text
                if activity := buffer.activity():
                    message["agentActivity"] = activity
        return self.list(pid, sid)

    def _mark_journal(self, project, state, runs):
        """Only the service's own empty journal may be collapsed in navigation."""
        sid = state.get("session_id")
        sessions = {s["id"]: s for s in project["sessions"]}
        journal = sessions.get(sid)
        if (not journal or journal.get("source") or journal.get("draftVersion")
                or journal.get("archived") or not journal.get("runIds")):
            return
        for rid in journal["runIds"]:
            run = runs.get(rid, {})
            source = run.get("taskSource") or {}
            origin = source.get("sessionId")
            if (run.get("sessionId") != sid or not source.get("messageId") or origin == sid
                    or origin != "dot" and origin not in sessions):
                return
        record = self.tasks.sessions.get(sid, materialize_messages=False)
        if record and record.get("project_id") == project["id"] and not record.get("messages"):
            journal["archiveOnly"] = True

    def annotate_turns(self, project):
        # The workspace heartbeat carries a revision only, never session text.
        with self._intake_lock:
            revisions = {}
            for (sid, _), buffer in self._preparing.items():
                revisions[sid] = revisions.get(sid, 0) + buffer.revision
        for row in project["sessions"]:
            if value := revisions.get(row["id"]):
                row["thinkingRevision"] = value

    def annotate(self, project):
        state = self._state(project["id"])
        if "workRevision" in state:
            project["maintenance"]["workRevision"] = state["workRevision"]
            project["maintenance"]["queue"] = [
                {key: work[key] for key in ("id", "title", "revision", "status", "source", "queuedAt")}
                for work in self._pending(state)
            ]
        versions = {v["run_id"]: v for v in state.get("versions", [])}
        runs = {r["id"]: r for r in project["runs"]}
        self._mark_journal(project, state, runs)
        for run in runs.values():
            if run["id"] == state.get("active_run_id") and run["status"] == "interrupted":
                run["canResume"] = True
            if version := versions.get(run["id"]):
                run["snapshotSha256"] = version["accepted_sha256"]
                run["versionNumber"] = version["number"]
                run["humanReview"] = state.get("humanReviews", {}).get(run["id"]) or {"status":"pending"}
            if earlier := runs.get(run.get("revisionOf")):
                earlier.setdefault("revisionRunIds", []).append(run["id"])
            if key := run.get("workId"):
                if work := state.get("work", {}).get(key):
                    run["workflowSha256"] = work["workflowSha256"]
                    run["workflowVersion"] = work["workflow"]["version"]
        for run in runs.values():
            if run.get("revisionRunIds") and run.get("humanReview", {}).get("status") == "pending":
                run["humanReview"] = {"status": "changes_requested"}

    def approve(self, pid, rid, payload):
        if set(payload) != {"snapshotSha256"} or not isinstance(payload["snapshotSha256"], str):
            raise ValueError("请核对要验收的版本摘要")
        _, item = self.tasks.accepted_version(pid, rid)
        digest = item["accepted_sha256"]
        if payload["snapshotSha256"] != digest:
            raise WorkConflict("交付内容与所选版本不一致，请重新打开原版本")
        with self._transaction(pid) as state:
            if not any(v["run_id"] == rid and v["accepted_sha256"] == digest for v in state.get("versions", [])):
                raise WorkConflict("该版本已不可验收")
            decisions = state.setdefault("humanReviews", {})
            return decisions.setdefault(rid, {"status": "approved", "snapshotSha256": digest, "at": time()})

    def resume_callback(self, rid):
        session = self.tasks.sessions.session_for_run(rid)
        if session:
            pid = session["project_id"]
            state = self._state(pid)
            if state.get("session_id") == session["id"] and state.get("active_run_id") == rid:
                return lambda directory: self.tasks._finish(pid, directory)
        return None

    def change(self, pid, payload):
        action = payload.get("action")
        with self._transaction(pid) as state:
            work = _lookup(state, payload)
            if work["status"] in ("starting", "started"):
                raise WorkConflict("已发起的需求请通过运行记录继续处理")
            if action == "cancel":
                work["status"] = "cancelled"
            elif action == "save" and work["status"] in ("ready", "blocked"):
                if set(payload) - {"workId", "revision", "action", "title", "requirements", "acceptance",
                                   "attachmentIds", "baseMode", "baseRunId"}:
                    raise ValueError("提议含未知字段")
                title, requirements, acceptance = task_card_fields(payload)
                base = _base(payload)
                if base != work["base"]:
                    work["autoBase"] = False
                work.pop("sessionPlan", None)
                work.update(title=title, requirements=requirements, acceptance=acceptance, base=base,
                            status="ready")
                work["source"]["attachmentIds"] = payload.get("attachmentIds")
                self._validate(pid, state, work)
                work["workflowSha256"] = self._definition(work)
            else:
                raise ValueError("当前提议不允许该操作")
            work.pop("error", None)
            work["revision"] += 1
            return _public(work)

    @staticmethod
    def _pending(state):
        return sorted((w for w in state.get("work", {}).values() if w["status"] in ("queued", "starting")),
                      key=lambda w: (w["queuedAt"], w["id"]))

    def start(self, pid, payload):
        follow = payload.get("followPrevious", False)
        if type(follow) is not bool or set(payload) - {"workId", "revision", "followPrevious"}:
            raise ValueError("无效的需求启动参数")
        with self.tasks._locks[pid]:
            with self._transaction(pid) as state:
                work = _lookup(state, payload)
                if work["status"] == "started":
                    return work["receipt"]
                if work["status"] not in ("ready", "queued", "starting"):
                    raise WorkConflict("这条提议还不能启动")
                if work["status"] == "ready":
                    self._validate(pid, state, work)
                    if self._definition(work) != work["workflowSha256"]:
                        raise WorkConflict("工作流已变化，请重新核对并保存提议")
                    pending = self._pending(state)
                    work.update(status="queued", queuedAt=time())
                    if work.get("autoBase", follow) and (pending or state.get("active_run_id")):
                        work["followPrevious"] = True
                        work["previousHead"] = state.get("accepted_run_id")
                queue = self._pending(state)
                if work["status"] == "queued" and (queue[0] != work or state.get("active_run_id")):
                    return {"queued": True, "workId": work["id"], "position": queue.index(work)+1,
                            "revision": work["revision"]}
                work["status"] = "starting"
            return self._execute(pid, work)

    def schedule_message(self, sid, mid):
        """A committed message is sufficient to proceed, even if its browser has gone away."""
        key = sid, mid
        with self._intake_lock:
            if key in self._preparing:
                return
            running = any(owner == sid for owner, _ in self._preparing)
            self._preparing[key] = SessionThinking()
        if running:
            return
        try:
            self.tasks.manager._pool.submit(lambda: self._consume_queue(key))
        except RuntimeError:
            with self._intake_lock:
                pending = [item for item in self._preparing if item[0] == sid]
                for item in pending:
                    self._preparing.pop(item)
            for item in pending:
                self.tasks.sessions.finish_submission(*item, "运行服务正在关闭，请稍后再试")

    def _consume_queue(self, key):
        # Keep follow-ups on the same conversation ordered. Other sessions remain independent.
        while key is not None:
            sid, mid = key
            with self._intake_lock:
                thinking = self._preparing[key]
            error = None
            try:
                self._consume_message(sid, mid, thinking)
            except (ValueError, LookupError, RuntimeError) as exc:
                error = str(exc) or "服务端暂时无法整理或执行这条需求"
            except OSError:
                error = "无法读取需求或保存任务，请检查项目目录和存储空间"
            except Exception as exc:
                error = f"主会话处理失败（{type(exc).__name__}），请检查模型和项目状态后重试。"
            try:
                self.tasks.sessions.finish_submission(
                    sid, mid, error, failed_reasoning=thinking.text(streaming=True) if error else "")
            except OSError:
                # The pending flag remains on disk for idempotent recovery.
                pass
            finally:
                with self._intake_lock:
                    self._preparing.pop(key, None)
                    key = next((item for item in self._preparing if item[0] == sid), None)

    def _consume_message(self, sid, mid, thinking):
        session = self.tasks.sessions.get(sid, materialize_messages=False)
        if not session:
            return
        message = task_source_messages(session, mid)[-1]
        intent, target = message.get("pendingWork"), message["draftSubmission"]
        if not intent:
            return
        pid = session["project_id"]
        if (target["projectId"] != pid or target["workflowId"] != session.get("workflow_id")
                or session.get("visibility") == "archived"):
            raise WorkConflict("会话归属或工作流已变化，请重新整理需求")
        work = next((w for w in self.list(pid, sid) if w["source"]["messageId"] == mid), None)
        if not work:
            binding = self.tasks.binding(pid) or {}
            base = intent.get("base") or {"baseRunId": binding.get("accepted_run_id")}
            if not base["baseRunId"]:
                base = {"baseMode": "working-directory", "baseRunId": None}
            request = {"sessionId": sid, "messageId": mid, **base}
            links = {k: intent[k] for k in ("revisionOf", "parentWork") if k in intent}
            self._validate_links(pid, self._state(pid), links)
            if intent.get("agent"):
                from .project_session import respond_to_project
                respond_to_project(self.tasks, session, request, binding, thinking, links)
                return
            proposal = project_task_draft(self.tasks, pid, request, submitted=True, thinking=thinking)
            work = self.record(pid, request, proposal, links, auto_base="base" not in intent)
        self.start_intent(pid, intent, work)

    def start_intent(self, pid, intent, work):
        # Never submit an edited, withdrawn or dispatched card again on recovery.
        if not intent["defer"] and work["status"] == "ready" and work["revision"] == 1:
            return self.start(pid, {"workId": work["id"], "revision": work["revision"]})
        return {"status": work["status"], "id": work.get("runId")}

    def finish_agent(self, pid, work_id, thinking):
        with self._transaction(pid) as state:
            work = state["work"][work_id]
            if "sessionPlan" in work:
                work["sessionPlan"]["activity"] = [
                    {**activity, "subject": work["title"]} if activity["tool"] == "start_work" else activity
                    for activity in thinking.activity()
                ]
                if text := thinking.text():
                    work["reasoning"] = text

    def resume_pending(self):
        """Read only project work saved by this service, independently of any open browser."""
        for sid, mid in self.tasks.sessions.pending_submissions():
            self.schedule_message(sid, mid)
        for project in self.tasks.sessions.list_projects():
            pid = project["id"]
            if project.get("archived"):
                continue
            try:
                if self._pending(self._state(pid)):
                    self.tasks.manager._pool.submit(lambda p=pid: self.drain(p))
            except (OSError, RuntimeError, ValueError):
                continue

    def drain(self, pid):
        with self.tasks._locks[pid]:
            while True:
                state = self._state(pid)
                pending = self._pending(state)
                if not pending:
                    return
                first = pending[0]
                if first["status"] != "starting" and state.get("active_run_id"):
                    if self.tasks.binding(pid) and self._state(pid).get("active_run_id"):
                        return
                with self._transaction(pid) as state:
                    waiting = self._pending(state)
                    if not waiting or first != waiting[0]:
                        continue
                    row = waiting[0]
                    if row["status"] == "queued":
                        if state.get("active_run_id"):
                            return
                        if row.pop("followPrevious", False):
                            latest = state.get("accepted_run_id")
                            if not latest or latest == row.get("previousHead") or state.get("last_rejection"):
                                row.update(status="blocked", error="前序运行没有发布新版本，请重新选择起点并保存提议。")
                                continue
                            row["base"] = {"baseRunId": latest}
                        row["status"] = "starting"
                try:
                    self._execute(pid, row)
                except (OSError, RuntimeError, LookupError, ValueError):
                    if self._state(pid)["work"][row["id"]]["status"] != "blocked":
                        raise
                    continue
                if self._state(pid).get("active_run_id"):
                    return

    def _execute(self, pid, work):
        payload = {k: work[k] for k in ("title", "requirements", "acceptance", "source", "partId") if k in work}
        payload.update(work["base"], requestId=work["id"], workflowId=work["workflow"]["id"])
        try:
            self._validate(pid, self._state(pid), work)
            run = submit_task(self.tasks, pid, payload, work=work)
            receipt = {k: run.get(k) for k in ("id", "status", "session_id", "project_id", "base_run_id", "workflow_id")}
        except (OSError, RuntimeError, LookupError, ValueError) as exc:
            with self._transaction(pid) as state:
                state["work"][work["id"]].update(status="blocked", error=str(exc)[:240])
            raise
        with self._transaction(pid) as state:
            state["work"][work["id"]].update(status="started", runId=run["id"], receipt=receipt)
        return receipt
