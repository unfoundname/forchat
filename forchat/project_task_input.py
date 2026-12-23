"""Pin the approved task and its original conversation attachments in a run seed."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from .atomic_file import read_regular_file
from .input_snapshot import freeze_input_tree
from .secrets_runtime import redact_secrets
from .session_attachments import (
    ATTACHMENT_ID,
    MAX_TEXT_CHARS,
    MAX_TOTAL_MEDIA_BYTES,
    MEDIA_SUFFIX,
    attachment_display_name,
    attachment_path,
)
from .session_store import DOT_SESSION

_MESSAGE_ID = re.compile(r"m-[0-9a-f]{12}")


def task_base_mode(payload: dict) -> str | None:
    if "baseMode" not in payload:
        return None
    if payload["baseMode"] != "working-directory" or payload.get("baseRunId") is not None:
        raise ValueError("在项目工作目录开发时不能同时选择历史版本")
    return "working-directory"


def task_card_fields(payload: dict) -> tuple[str, str, str]:
    fields = []
    for key, label, maximum in (("title", "任务名称", 120), ("requirements", "最终要求", 6000),
                                ("acceptance", "验收条件", 4000)):
        value = payload.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > maximum:
            raise ValueError(f"请填写{label}（最多 {maximum} 字）")
        fields.append(value.strip())
    return fields[0], fields[1], fields[2]


def task_source_messages(session: dict, message_id: str, *, require_latest: bool = False) -> list[dict]:
    """Select conversation data through the exact user turn being handed off."""
    messages = session["messages"]
    for index, message in enumerate(messages):
        if message["role"] == "user" and message["id"] == message_id:
            if require_latest and any(later["role"] == "user" for later in messages[index + 1:]):
                raise ValueError("会话已有新消息，请从最新消息重新生成任务草稿")
            return messages[:index + 1]
    raise ValueError("找不到交接的用户消息")


def task_source_attachments(messages: list[dict]) -> dict:
    return {attachment["id"]: (message["id"], attachment)
            for message in messages if message["role"] == "user"
            for attachment in message.get("attachments", [])}


def validated_attachment_ids(available: dict, selected) -> list[str]:
    if (not isinstance(selected, list) or len(selected) > 40
            or any(not isinstance(key, str) or not ATTACHMENT_ID.fullmatch(key) or key not in available
                   for key in selected)
            or len(set(selected)) != len(selected)):
        raise ValueError("只能选择同一会话中这条消息及之前的附件（最多 40 个）")
    return selected


def source_conversation(source: dict, message_id: str, selected: list[str]) -> bytes:
    """Archive the visible discussion separately from the approved execution brief."""
    turns = task_source_messages(source, message_id)
    if source.get("id") == DOT_SESSION or source.get("personal") or source.get("project_id") == DOT_SESSION:
        # A personal Dot thread can discuss unrelated projects.
        turns = [m for m in turns if m["id"] == message_id or any(
            a["id"] in selected for a in m.get("attachments", []) if m["role"] == "user")]
    records = [{"id": m["id"], "role": m["role"], "text": redact_secrets(m.get("text") or "")}
               for m in turns if m["role"] in ("user", "assistant") and not m.get("session_context")]
    return json.dumps(records, ensure_ascii=False, indent=2).encode("utf-8")


def attachment_bytes(store, session_id: str, attachment: dict) -> tuple[str, str, bytes]:
    """Return the original bytes and a safe filename derived from storage metadata."""
    attachment_id = attachment["id"]
    if not ATTACHMENT_ID.fullmatch(attachment_id):
        raise ValueError("附件 ID 无效")
    if attachment["kind"] == "text":
        path = attachment_path(store.root.resolve(), attachment_id)
        try:
            data = read_regular_file(path, 4 * MAX_TEXT_CHARS) if path.resolve() == path else None
            if data is not None:
                data.decode("utf-8")
                return f"{attachment_id}.txt", "text/plain", data
        except (OSError, RuntimeError, UnicodeDecodeError):
            pass
        raise ValueError("原始文本附件已不可读取")
    media = store.get_media(session_id, attachment_id)
    if media is None:
        raise ValueError("原始媒体附件已不可读取")
    media_type, data = media
    return attachment_id + MEDIA_SUFFIX[media_type], media_type, data


def freeze_task_input(store, session_id: str, message_id: str, goal: str, destination: Path,
                      *, attachment_ids: list[str] | None = None, handoff_id: str | None = None,
                      require_latest_source: bool = False, reuse_confirmed_input: bool = False) -> str:
    """Copy selected attachments from the source user turn or earlier in the same session."""
    if (not isinstance(message_id, str) or not _MESSAGE_ID.fullmatch(message_id)
            or not isinstance(goal, str) or not goal.strip()):
        raise ValueError("交接需要来源消息和最终要求")
    source = store.get(session_id, materialize_messages=False)
    if source is None:
        if not reuse_confirmed_input or require_latest_source or attachment_ids != []:
            raise ValueError("找不到交接的会话")
        available = {}
    else:
        available = task_source_attachments(task_source_messages(source, message_id, require_latest=require_latest_source))
    ids = validated_attachment_ids(available, list(available) if attachment_ids is None else attachment_ids)

    if handoff_id is not None and not re.fullmatch(r"(?:retry|task)-[a-z0-9][a-z0-9-]{7,47}", handoff_id):
        raise ValueError("无效的任务交接 ID")
    folder = Path("forchat-input") / (handoff_id or message_id)
    target = destination / folder
    if target.parent.resolve() != destination.resolve() / folder.parent:
        raise ValueError("交接文件夹不能是链接")
    brief = {"schema_version": 1, "session_id": session_id, "message_id": message_id,
             "goal": goal.strip(), "attachments": []}
    with TemporaryDirectory(prefix="forchat-task-input-") as temp:
        files = Path(temp).resolve()
        media_bytes = 0
        for key in ids:
            source_message, attachment = available[key]
            filename, media_type, data = attachment_bytes(store, session_id, attachment)
            digest = hashlib.sha256(data).hexdigest()
            if (original := attachment.get("sha256")) is not None and digest != original:
                raise ValueError("原始会话附件已变化，请重新确认任务")
            if attachment["kind"] in ("image", "audio"):
                media_bytes += len(data)
                if media_bytes > MAX_TOTAL_MEDIA_BYTES:
                    raise ValueError("一次任务交接的图片和录音总大小不能超过 20 MiB")
            (files / filename).write_bytes(data)
            brief["attachments"].append({
                "id": key, "message_id": source_message, "kind": attachment["kind"],
                "name": attachment_display_name(attachment["name"], attachment["kind"]), "media_type": media_type,
                "path": (folder / filename).as_posix(), "sha256": digest,
            })
        brief_path = files / "brief.json"
        if source is not None:
            transcript = source_conversation(source, message_id, ids)
            (files / "conversation.json").write_bytes(transcript)
            brief["source_conversation"] = {
                "path": (folder / "conversation.json").as_posix(),
                "sha256": hashlib.sha256(transcript).hexdigest(),
            }
        brief_path.write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8")
        brief_sha256 = hashlib.sha256(brief_path.read_bytes()).hexdigest()
        freeze_input_tree(files, target)

    manifest = (folder / "brief.json").as_posix()
    pins = [{"path": manifest, "sha256": brief_sha256}]
    pins.extend({"path": item["path"], "sha256": item["sha256"]} for item in brief["attachments"])
    lines = [
        goal.strip(),
        f"本轮要求已在上面完整列出，原件在 {manifest}。仅核对附件或争议时需要打开。",
        "交接文件及附件由宿主固定。派工只写本次工具要求的字段，任务描述无需重复文件清单、哈希或整份要求。\n"
        f"```json\n{json.dumps(pins, ensure_ascii=False, indent=2)}\n```",
    ]
    return "\n\n".join(lines)
