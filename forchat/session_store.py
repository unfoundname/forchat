"""Small durable store for project sessions, chat messages and briefs.

Runs themselves remain owned by the runtime event log. This store only keeps
the session-level conversation and the hand-off brief that points at a run.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Any

from .atomic_file import read_regular_file, write_atomic_text
from .session_attachments import (
    ATTACHMENT_ID,
    MAX_MEDIA_MIB,
    MEDIA_SUFFIX,
    AttachmentInput,
    attachment_display_name,
    attachment_path,
)
from .session_drafts import DraftMixin, _first_message_title, _remove_blobs, save_attachments
from .worker_forms import saved_worker_form

DISCUSSION_ACCESS_MODES = ("workspace", "full")
DOT_SESSION = "dot"


def discussion_access_mode(value: Any) -> str:
    if value not in DISCUSSION_ACCESS_MODES:
        raise ValueError("访问权限必须是工作区内或完全访问")
    return value


class SessionStore(DraftMixin):
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.path = self.root / "sessions.json"
        self._lock = threading.RLock()
        self._replying: set[str] = set()
        self._data: dict[str, Any] = {"sessions": {}}
        if self.path.is_file():
            try:
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._data = {"sessions": {}}
        self._data.setdefault("sessions", {})
        self._data.setdefault("projects", {
            "default": {"id": "default", "name": "默认项目", "created_at": time.time()},
        })

    def _save(self) -> None:
        write_atomic_text(self.path, json.dumps(self._data, ensure_ascii=False, indent=2))

    def list_projects(self) -> list[dict[str, Any]]:
        with self._lock:
            return sorted(self._data["projects"].values(), key=lambda item: item.get("created_at", 0))

    def create_project(self, name: str, *, setup: Callable[[str], AbstractContextManager[None]] | None = None) -> dict[str, Any]:
        project_id = f"p-{uuid.uuid4().hex[:8]}"
        with setup(project_id) if setup is not None else nullcontext():
            return self.ensure_projects([{"id": project_id, "name": name.strip() or "未命名项目"}])[0]

    def update_project(self, project_id: str, action: str, name: str | None = None) -> dict[str, Any] | None:
        with self._lock:
            projects = self._data["projects"]
            sessions = self._data["sessions"]
            original = projects.get(project_id)
            if original is None:
                return None
            changes = {"pin": ("pinned", True), "unpin": ("pinned", False),
                       "archive": ("archived", True), "restore": ("archived", False)}
            if action == "rename":
                if not isinstance(name, str) or not 1 <= len(name.strip()) <= 50:
                    raise ValueError("项目名称须为 1 至 50 个字符")
                name = name.strip()
                if any(key != project_id and item["name"].casefold() == name.casefold() for key, item in projects.items()):
                    raise ValueError("项目名称已存在")
                field, value = "name", name
                self._data["sessions"] = {key: {**item, "project_name": name} if item["project_id"] == project_id else item
                                          for key, item in sessions.items()}
            elif isinstance(action, str) and action in changes:
                field, value = changes[action]
            else:
                raise ValueError("无效的项目管理操作")
            updated = {**original, field: value}
            projects[project_id] = updated
            try:
                self._save()
            except OSError:
                projects[project_id] = original
                self._data["sessions"] = sessions
                raise
            return dict(updated)

    def ensure_projects(self, items: list[dict]) -> list[dict]:
        """Resolve the identities of all projects in a dispatch in one durable write."""
        with self._lock:
            original = self._data["projects"]
            projects = dict(original)
            names = {p["name"].strip().casefold(): key for key, p in projects.items()}
            result = []
            for item in items:
                project_id, name = item["id"], item["name"].strip()
                if not project_id or project_id == DOT_SESSION or not name:
                    raise ValueError("请提供有效的项目 ID 和名称")
                if project_id in projects and projects[project_id]["name"] != name:
                    raise ValueError("项目 ID 已被其他项目使用")
                if names.get(name.casefold(), project_id) != project_id:
                    raise ValueError(f"项目名称已存在：{name}")
                project = projects.setdefault(project_id, {"id": project_id, "name": name, "created_at": time.time()})
                names[name.casefold()] = project_id
                result.append(dict(project))
            if len(projects) != len(original):
                self._data["projects"] = projects
                try:
                    self._save()
                except OSError:
                    self._data["projects"] = original
                    raise
            return result

    def list_sessions(self, *, display_names: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            sessions = sorted(self._data["sessions"].values(), key=lambda item: item.get("updated_at", 0), reverse=True)
            if versions := self._data.get("composers"):
                sessions = [{**s, "draftVersion": versions[s["id"]]["version"]} if s["id"] in versions else s
                            for s in sessions]
            if not display_names:
                return sessions
            return [{**session, "messages": [
                self._message_view(session["id"], message, metadata_only=True) for message in session.get("messages", [])
            ]} for session in sessions]

    def get(self, session_id: str, *, materialize_messages: bool = True) -> dict[str, Any] | None:
        with self._lock:
            item = self._data["sessions"].get(session_id)
            if not item:
                return None
            snapshot = json.loads(json.dumps(item))
        if materialize_messages:
            snapshot["messages"] = [self._message_view(session_id, message) for message in snapshot.get("messages", [])]
        return snapshot

    def _message_view(self, session_id: str, message: dict[str, Any], *, metadata_only: bool = False) -> dict[str, Any]:
        if not metadata_only and any(event.get("type") == "worker_form" for event in message.get("events", [])):
            events = []
            for event in message["events"]:
                if event.get("type") == "worker_form":
                    if saved := saved_worker_form(self.root, session_id, event["form"]["id"]):
                        event = {**event, "form": saved}
                events.append(event)
            message = {**message, "events": events}
        if not message.get("attachments"):
            return message
        attachments = []
        for saved in message["attachments"]:
            attachment_id = saved["id"]
            label = attachment_display_name(saved["name"], saved["kind"])
            if metadata_only:
                attachments.append({**saved, "name": label})
                continue
            attachment = {"id": attachment_id, "kind": saved["kind"], "name": label}
            if saved["kind"] == "text":
                attachment["text"] = attachment_path(self.root, attachment_id).read_bytes().decode("utf-8")
            else:
                attachment["url"] = f"/sessions/{session_id}/attachments/{attachment_id}"
                if saved["kind"] == "audio":
                    attachment["media_type"] = saved["media_type"]
            attachments.append(attachment)
        return {**message, "attachments": attachments}

    def has_worker_form(self, session_id: str, form_id: str) -> bool:
        with self._lock:
            session = self._data["sessions"].get(session_id)
            return bool(session and any(
                event.get("type") == "worker_form" and event["form"]["id"] == form_id
                for message in session["messages"] if message["role"] == "assistant"
                for event in message.get("events", [])
            ))

    def get_media(self, session_id: str, attachment_id: str) -> tuple[str, bytes] | None:
        if not ATTACHMENT_ID.fullmatch(attachment_id):
            return None
        with self._lock:
            session = self._data["sessions"].get(session_id)
            if not session:
                return None
            media_type = next((
                attachment.get("media_type")
                for message in (*session["messages"], self._drafts().get(session_id, {}))
                for attachment in message.get("attachments", [])
                if attachment["id"] == attachment_id and attachment["kind"] in ("image", "audio")
            ), None)
        if media_type not in MEDIA_SUFFIX:
            return None
        root = self.root.resolve()
        path = attachment_path(root, attachment_id)
        try:
            data = read_regular_file(path, MAX_MEDIA_MIB * 1024 * 1024) if path.resolve() == path else None
            return (media_type, data) if data is not None else None
        except (OSError, RuntimeError):
            return None

    def create(
        self, title: str, project_id: str = "default", project_name: str = "默认项目", *,
        access_mode: str = "workspace", workflow_id: str | None = None, personal: bool = False,
        source: dict | None = None, context_text: str = "",
    ) -> dict[str, Any]:
        access_mode = discussion_access_mode(access_mode)
        now = time.time()
        session_id = DOT_SESSION if personal else f"s-{uuid.uuid4().hex[:12]}"
        item = {
            "id": session_id,
            "title": title.strip() or "未命名会话",
            "project_id": project_id,
            "project_name": project_name,
            "access_mode": access_mode,
            "workflow_id": workflow_id,
            "status": "discussing",
            "created_at": now,
            "updated_at": now,
            "messages": [],
            "briefs": [],
            "run_ids": [],
        }
        if source is not None:
            item["source"] = source
        if context_text:
            item["messages"].append({
                "id": f"m-{uuid.uuid4().hex[:12]}", "role": "assistant", "text": context_text,
                "created_at": now, "session_context": True,
            })
        with self._lock:
            if personal and session_id in self._data["sessions"]:
                return json.loads(json.dumps(self._data["sessions"][session_id]))
            if source is not None:
                existing = next((old for old in self._data["sessions"].values()
                                 if old.get("source") == source and old["project_id"] == project_id
                                 and old.get("visibility") != "archived"), None)
                if existing:
                    return json.loads(json.dumps(existing))
            self._data["sessions"][session_id] = item
            try:
                self._save()
            except OSError:
                self._data["sessions"].pop(session_id, None)
                raise
        return json.loads(json.dumps(item))

    def set_access_mode(self, session_id: str, mode: str) -> str | None:
        mode = discussion_access_mode(mode)
        return mode if self._set_preference(session_id, "access_mode", mode) else None

    def set_workflow(self, session_id: str, workflow_id: str | None) -> bool:
        return self._set_preference(session_id, "workflow_id", workflow_id)

    def select_dot_project(self, project_id: str) -> None:
        if not self._set_preference(DOT_SESSION, "selected_project_id", project_id):
            raise ValueError("找不到个人 Dot 会话。")

    def dot_selected_project(self) -> dict | None:
        with self._lock:
            selected = self._data["sessions"].get(DOT_SESSION, {}).get("selected_project_id")
            project = self._data["projects"].get(selected)
            return dict(project) if project and not project.get("archived") else None

    def _set_preference(self, session_id: str, field: str, value: str | None) -> bool:
        with self._lock:
            session = self._data["sessions"].get(session_id)
            if session is None:
                return False
            updated = {**session, field: value}
            if field == "workflow_id":
                updated["workflow_selected_by_user"] = True
            if field == "title":
                updated["updated_at"] = time.time()
            self._data["sessions"][session_id] = updated
            try:
                self._save()
            except OSError:
                self._data["sessions"][session_id] = session
                raise
            return True

    def update_title(self, session_id: str, title: str) -> bool:
        if not title.strip():
            raise ValueError("请输入会话名称")
        return self._set_preference(session_id, "title", title.strip())

    def archive(self, session_id: str) -> bool:
        return self._set_preference(session_id, "visibility", "archived")

    def restore(self, session_id: str) -> bool:
        return self._set_preference(session_id, "visibility", "active")

    def remove(self, session_id: str) -> bool:
        with self._lock:
            if session_id in self._replying:
                raise ValueError("会话正在回复中")
            item = self._data["sessions"].pop(session_id, None)
            if item is None:
                return False
            old = self._drafts().pop(session_id, None)
            try:
                self._save()
            except OSError:
                self._data["sessions"][session_id] = item
                if old:
                    self._drafts()[session_id] = old
                raise
            _remove_blobs(self.root, old)
            return True

    @contextmanager
    def current_turn_write(self, session_id: str, source: str):
        """Guard a conversation-scoped write against a superseding user turn."""
        with self._lock:
            item = self._data["sessions"].get(session_id)
            messages = item["messages"] if item else ()
            latest = next((m["id"] for m in reversed(messages) if m["role"] == "user"), None)
            if source != latest:
                raise ValueError("这条消息已不是当前用户回合，不能继续修改。")
            yield

    @contextmanager
    def reply_slot(self, session_id: str):
        with self._lock:
            acquired = session_id not in self._replying
            if acquired:
                self._replying.add(session_id)
        try:
            yield acquired
        finally:
            if acquired:
                with self._lock:
                    self._replying.discard(session_id)

    def add_message(
        self, session_id: str, role: str, text: str, attachments: list[AttachmentInput] | None = None,
        *, reasoning: str = "", events: list[dict] | None = None, reply_to: str | None = None,
        access_mode: str | None = None, elapsed_seconds: float | None = None, agent_base: dict | None = None,
        request_id: str | None = None, draft_version: int | None = None, submit_draft: dict | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            item = self._data["sessions"].get(session_id)
            if not item:
                return None
            if replay := self._submission(item, request_id, role, text, attachments, draft_version, submit_draft):
                return replay
            if submit_draft is not None:
                text, fields = self._submitted_fields(item, submit_draft, draft_version)
            message = {
                **(fields if submit_draft is not None else {}),
                "id": f"m-{uuid.uuid4().hex[:12]}",
                "role": role if role in ("user", "assistant", "system") else "user",
                "text": text,
                "created_at": time.time(),
                **({"requestId": request_id} if request_id else {}),
            }
            if message["role"] == "user":
                current_mode = item.get("access_mode", "workspace")
                if access_mode is not None and discussion_access_mode(access_mode) != current_mode:
                    raise ValueError("当前会话的访问权限已变化")
                message["access_mode"] = current_mode
            if message["role"] == "assistant":
                if agent_base is not None:
                    message["agentBase"] = {"baseRunId": agent_base.get("baseRunId")}
                if reasoning:
                    message["reasoning"] = reasoning
                if events:
                    message["events"] = events
                if reply_to:
                    message["reply_to"] = reply_to
                if elapsed_seconds is not None:
                    message["elapsed_seconds"] = elapsed_seconds
            written = []
            previous_updated_at = item["updated_at"]
            previous_title = item["title"]
            session_title = ""
            if (message["role"] == "user" and previous_title in ("新会话", "未命名会话")
                    and not any(old.get("role") == "user" for old in item["messages"])):
                session_title = _first_message_title(text, attachments or [])
                if not session_title and message.get("attachments"):
                    session_title = message["attachments"][0]["name"][:28]
            try:
                if attachments:
                    message["attachments"] = save_attachments(self.root, attachments, written)
                old = self._drafts().get(session_id)
                if draft_version is not None:
                    self._drafts()[session_id] = {"version": draft_version + 1}
                item["messages"].append(message)
                item["updated_at"] = message["created_at"]
                if session_title:
                    item["title"] = session_title
                try:
                    self._save()
                except OSError:
                    item["messages"].pop()
                    if draft_version is not None:
                        self._drafts()[session_id] = old or {"version": draft_version}
                    item["updated_at"] = previous_updated_at
                    item["title"] = previous_title
                    raise
            except OSError:
                for path in written:
                    path.unlink(missing_ok=True)
                raise
            if draft_version is not None and submit_draft is None:
                _remove_blobs(self.root, old)
        saved = self._message_view(session_id, message)
        return {**saved, "session_title": session_title} if session_title else saved

    @staticmethod
    def _brief(session_id: str, title: str, body: str, run_id: str | None = None) -> dict[str, Any]:
        return {"id": f"b-{uuid.uuid4().hex[:12]}", "session_id": session_id,
                "title": title.strip() or "执行 brief", "body": body, "created_at": time.time(), "run_id": run_id}

    def add_brief(self, session_id: str, title: str, body: str) -> dict[str, Any] | None:
        with self._lock:
            item = self._data["sessions"].get(session_id)
            if not item:
                return None
            brief = self._brief(session_id, title, body)
            item["briefs"].append(brief)
            item["updated_at"] = brief["created_at"]
            self._save()
            return brief

    def attach_run(self, session_id: str, run_id: str, *, link_brief: bool = True,
                   brief: tuple[str, str] | None = None, workflow_id: str | None = None) -> dict[str, Any] | None:
        with self._lock:
            sessions = self._data["sessions"]
            original = sessions.get(session_id)
            if not original:
                return None
            item = {**original, "run_ids": original["run_ids"].copy(),
                    "briefs": [entry.copy() for entry in original["briefs"]]}
            if run_id not in item["run_ids"]:
                item["run_ids"].append(run_id)
                if workflow_id is not None and not item.get("workflow_selected_by_user"):
                    item["workflow_id"] = workflow_id
            if brief is not None:
                if not any(entry.get("run_id") == run_id for entry in item["briefs"]):
                    item["briefs"].append(self._brief(session_id, *brief, run_id))
            elif link_brief:
                for entry in reversed(item["briefs"]):
                    if not entry.get("run_id"):
                        entry["run_id"] = run_id
                        break
            item["status"] = "running"
            item["updated_at"] = time.time()
            sessions[session_id] = item
            try:
                self._save()
            except OSError:
                sessions[session_id] = original
                raise
            return json.loads(json.dumps(item))

    def session_for_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            for item in self._data["sessions"].values():
                if run_id in item.get("run_ids", []):
                    return json.loads(json.dumps(item))
            return None

    def sync_runs(self, runs: list[dict[str, Any]]) -> None:
        """Reflect terminal run state back onto the owning session."""
        statuses = {str(item.get("id")): str(item.get("status")) for item in runs}
        with self._lock:
            changed = False
            for item in self._data["sessions"].values():
                for run_id in item.get("run_ids", []):
                    status = statuses.get(run_id)
                    if status in ("done", "failed", "killed") and item.get("status") != status:
                        item["status"] = status
                        item["updated_at"] = time.time()
                        changed = True
            if changed:
                self._save()

