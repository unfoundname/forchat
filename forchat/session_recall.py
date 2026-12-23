"""Read the visible transcript of a bound conversation without replaying every turn."""
from __future__ import annotations

import re
from collections.abc import Sequence

from .memory_payload import memory_page_length, memory_payload
from .memory_store import contains_memory_credential
from .secrets_runtime import redact_secrets
from .session_attachments import ATTACHMENT_ID, ATTACHMENT_LABELS, attachment_display_name
from .text import TOOL_RESULT_CONTEXT_CHARS


def _visible_messages(history: Sequence[dict]):
    for message in reversed(history):
        if message.get("role") in ("user", "assistant") and not message.get("session_context"):
            yield message


def _visible_text(message: dict) -> str:
    text = redact_secrets(message.get("text", ""))
    return "«redacted»" if contains_memory_credential(text) else text


def _attachments(message: dict) -> list[dict]:
    return [{"id": item["id"], "kind": item["kind"],
             "name": attachment_display_name(item["name"], item["kind"])}
            for item in message.get("attachments", []) if message["role"] == "user"
            and item.get("kind") in ATTACHMENT_LABELS and ATTACHMENT_ID.fullmatch(item["id"])]


def search_history(history: Sequence[dict], query: str, offset: int) -> dict:
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 200:
        raise ValueError("请提供 1 至 200 字的历史消息关键词。")
    pattern = re.compile(re.escape(query.strip()), re.IGNORECASE)
    entries = []
    skipped = 0
    for message in _visible_messages(history):
        text = _visible_text(message)
        match = pattern.search(text)
        if match:
            excerpt = text[max(0, match.start() - 40):match.end() + 80]
        else:
            excerpt = ""
            for item in _attachments(message):
                kind = ATTACHMENT_LABELS[item["kind"]]
                search_terms = f"{kind}附件 {item['kind']} {item['name']}"
                if item["kind"] == "audio":
                    search_terms += " 音频"
                if pattern.search(search_terms):
                    excerpt = f"{kind}附件 · {item['name']}"
                    break
        if not excerpt:
            continue
        if skipped < offset:
            skipped += 1
            continue
        entry = {"id": message["id"], "role": message["role"], "excerpt": excerpt}
        cursor = offset + len(entries)
        candidate = {"entries": [*entries, entry], "next_offset": cursor + 1}
        if len(entries) == 8 or len(memory_payload(candidate)) > TOOL_RESULT_CONTEXT_CHARS:
            return {"entries": entries, "next_offset": cursor}
        entries.append(entry)
    return {"entries": entries, "next_offset": None}


def read_history(history: Sequence[dict], identity: str, offset: int) -> dict:
    for message in _visible_messages(history):
        if message["id"] == identity:
            text = _visible_text(message)
            if offset > len(text):
                raise ValueError("消息续读位置超出范围。")
            result = {"id": identity, "role": message["role"], "next_offset": None}
            if attachments := _attachments(message):
                result["attachments"] = attachments
            page = text[offset:offset + 3000]
            end = offset + memory_page_length(page, result)
            return {**result, "text": text[offset:end], "next_offset": end if end < len(text) else None}
    raise ValueError("本次对话的历史中没有这条消息。")
