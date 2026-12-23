"""Optimistic, session-scoped drafts and replay-safe message submission."""
from __future__ import annotations

import re
import time
import uuid
from contextlib import suppress
from hashlib import sha256

from .atomic_file import write_atomic_bytes
from .session_attachments import ATTACHMENT_ID, AttachmentInput, attachment_path, parse_attachments
from .session_elements import describe_element, validate_element


def _first_message_title(text: str, attachments: list[AttachmentInput]) -> str:
    source = text.strip() or next(
        (attachment.content.decode("utf-8").strip() for attachment in attachments
         if attachment.kind == "text"),
        "",
    )
    if not source:
        if attachments and all(item.kind == "audio" for item in attachments):
            return "录音讨论"
        return "图片讨论" if attachments else ""
    first_line = " ".join(source.splitlines()[0].split())
    title = first_line.rstrip("。！？!?") or first_line
    return title if len(title) <= 28 else f"{title[:27].rstrip()}…"


class DraftConflict(ValueError):
    pass


def _metadata(item):
    data = {"kind": item.kind, "name": item.name, "sha256": sha256(item.content).hexdigest()}
    if item.media_type:
        data["media_type"] = item.media_type
    return data


def save_attachments(root, attachments, written):
    rows = []
    for item in attachments or []:
        identity = f"a-{uuid.uuid4().hex}"
        path = attachment_path(root, identity)
        write_atomic_bytes(path, item.content)
        written.append(path)
        rows.append({"id": identity, **_metadata(item)})
    return rows


def _remove_blobs(root, draft):
    for item in (draft or {}).get("attachments", []):
        if ATTACHMENT_ID.fullmatch(item["id"]):
            with suppress(OSError):
                attachment_path(root, item["id"]).unlink(missing_ok=True)


def _version(draft, expected):
    if type(expected) is not int or expected < 0:
        raise ValueError("需要当前草稿版本")
    if expected != (draft or {}).get("version", 0):
        raise DraftConflict("另一个窗口已更新此草稿，请先核对内容")


def _fields(data):
    if set(data) - {"version", "text", "attachments", "defer", "citation", "base", "discussion"}:
        raise ValueError("草稿字段无效")
    text = data.get("text", "")
    if not isinstance(text, str) or len(text) > 100_000 or type(data.get("defer", False)) is not bool:
        raise ValueError("草稿需要有效的文本和记录选项")
    text.encode("utf-8")
    fields = {"text": text, "defer": data.get("defer", False)}
    if type(data.get("discussion",False)) is not bool or (data.get("discussion") and fields["defer"]):
        raise ValueError("请选择一种消息用途")
    fields["discussion"] = data.get("discussion",False)
    if (citation := data.get("citation")) is not None:
        if not isinstance(citation, dict) or set(citation) - {"parentWork","element"} != {"text", "runId", "token"} or not all(
            isinstance(value, str) and len(value) <= (24_000 if key == "text" else 192)
            for key, value in citation.items() if key not in ("parentWork", "element")
        ):
            raise ValueError("草稿引用无效")
        if "element" in citation:
            if "parentWork" in citation:
                raise ValueError("网页引用不能改变上级需求。")
            citation = {**citation, "element": validate_element(citation["element"])}
        if "parentWork" in citation:
            parent = citation["parentWork"]
            if (not isinstance(parent,dict) or set(parent) != {"runId","workerId","delivery"}
                    or parent["runId"] != citation["runId"] or not isinstance(parent["workerId"],str)
                    or not 0 < len(parent["workerId"]) <= 120 or type(parent["delivery"]) is not int
                    or parent["delivery"] < 1):
                raise ValueError("草稿上级需求无效")
        fields["citation"] = citation
    if (base := data.get("base")) is not None:
        if base != {"baseRunId": None, "baseMode": "working-directory"} and not (
            isinstance(base, dict) and set(base) == {"baseRunId"} and isinstance(base["baseRunId"], str)
            and 1 <= len(base["baseRunId"]) <= 120
        ):
            raise ValueError("起始版本无效")
        fields["base"] = base
    return fields


class DraftMixin:
    def _drafts(self):
        return self._data.setdefault("composers", {})

    def get_draft(self, sid):
        with self._lock:
            if sid not in self._data["sessions"]:
                return None
            return self._message_view(sid, dict(self._drafts().get(sid, {"version": 0})))

    def save_draft(self, sid, data):
        fields = _fields(data)
        uploads = parse_attachments(data["attachments"]) if "attachments" in data else None
        with self._lock:
            session = self._data["sessions"].get(sid)
            if not session:
                return None
            if session.get("visibility") == "archived" or self._data["projects"].get(
                session["project_id"], {}).get("archived"):
                raise DraftConflict("已归档的会话不可编辑")
            old = self._drafts().get(sid)
            _version(old, data.get("version"))
            written = []
            try:
                assets = ((old or {}).get("attachments", []) if uploads is None
                          else save_attachments(self.root, uploads, written))
                self._drafts()[sid] = {"version": data["version"] + 1, **fields, "attachments": assets}
                self._save()
            except (OSError, ValueError):
                self._drafts().pop(sid, None)
                if old:
                    self._drafts()[sid] = old
                for path in written:
                    path.unlink(missing_ok=True)
                raise
            if uploads is not None:
                _remove_blobs(self.root, old)
            return self.get_draft(sid)

    def _submitted_fields(self, session, target, version):
        sid = session["id"]
        if (session["project_id"] != target["projectId"] or session.get("workflow_id") != target["workflowId"]
                or session.get("visibility") == "archived" or session.get("personal")
                or self._data["projects"].get(session["project_id"], {}).get("archived")):
            raise DraftConflict("会话归属或工作流已改变，请核对后再发送")
        draft = self._drafts().get(sid) or {}
        text = draft.get("text", "").strip()
        if not text and not draft.get("attachments"):
            raise DraftConflict("服务端没有可发送的草稿")
        # The same atomic save transfers the original upload references and
        # consumes the draft. No second upload, temporary name or client ID.
        fields = {"draftSubmission": {**target, "version": version}}
        authored_size = len(text)
        if draft.get("attachments"):
            fields["attachments"] = draft["attachments"]
        citation = draft.get("citation") or {}
        if "element" in citation:
            text = describe_element(citation["element"]) + "\n\n" + text
        elif citation:
            prefix = "追加子需求" if citation.get("parentWork") else "修改已交付版本" if citation["runId"] else "文件引用"
            text = "\n\n".join(filter(None, [prefix, citation["text"], text]))
        if not draft.get("discussion"):
            intent = {"defer": draft.get("defer", False)}
            if target.get("agent"):
                intent["agent"] = True
                intent["textStart"] = len(text) - authored_size
            if "base" in draft:
                intent["base"] = draft["base"]
            if "parentWork" in citation:
                intent["parentWork"] = citation["parentWork"]
            elif citation.get("runId"):
                intent["revisionOf"] = citation["runId"]
            fields["pendingWork"] = intent
        return text, fields

    def pending_submissions(self):
        with self._lock:
            return [(s["id"], m["id"]) for s in self._data["sessions"].values()
                    for m in s["messages"] if m.get("pendingWork") and m.get("draftSubmission")]

    def finish_submission(self, sid, mid, error=None, *, failed_reasoning=""):
        with self._lock:
            session = self._data["sessions"].get(sid)
            row = next((m for m in (session or {}).get("messages", []) if m["id"] == mid), None)
            if not row or not row.get("pendingWork"):
                return
            intent, previous = row.pop("pendingWork"), session["updated_at"]
            if error:
                row["workError"] = str(error)[:240]
                if failed_reasoning:
                    row["workReasoning"] = failed_reasoning
            session["updated_at"] = time.time()
            try:
                self._save()
            except OSError:
                row.pop("workError", None)
                row.pop("workReasoning", None)
                row["pendingWork"], session["updated_at"] = intent, previous
                raise

    def _submission(self, session, key, role, text, attachments, version, target):
        if target is not None and (not isinstance(target, dict) or set(target) - {"agent"} != {"projectId", "workflowId"}
                                   or type(target.get("agent", False)) is not bool
                                   or not key or type(version) is not int or attachments or text):
            raise ValueError("发送已存草稿只需项目、工作流、请求编号与版本")
        if key is not None:
            if role != "user" or not isinstance(key, str) or not re.fullmatch("[a-zA-Z0-9_-]{8,96}", key):
                raise ValueError("无效的消息请求编号")
            previous = next((m for m in reversed(session["messages"]) if m.get("requestId") == key), None)
            if previous:
                if target is not None or "draftSubmission" in previous:
                    if target is None or previous.get("draftSubmission") != {**target, "version": version}:
                        raise DraftConflict("该请求编号已用于其他草稿")
                    return self._message_view(session["id"], previous)
                old = [{k: v for k, v in row.items() if k != "id"} for row in previous.get("attachments", [])]
                if previous["text"] != text or old != [_metadata(a) for a in attachments or []]:
                    raise DraftConflict("该消息请求编号已用于其他内容")
                return self._message_view(session["id"], previous)
        if version is not None:
            if role != "user" or not key:
                raise ValueError("发送草稿须提供消息请求编号")
            _version(self._drafts().get(session["id"]), version)
        return None
