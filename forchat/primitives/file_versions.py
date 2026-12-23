"""A worker's observations of its own checkout. Never a source of file bytes."""
from __future__ import annotations

import json
import os

from .context_ranges import exchanges
from .tool_context import record_pruned


def guard_known_version(runtime, worker, operation, args):
    """Pass a known version to the existing locked check. No prerequisite read."""
    if operation not in ("write_file", "edit_file") or not isinstance(args, dict):
        return args
    if "expected_sha256" in args or args.get("expected_mtime"):
        return args
    location = runtime._file_location(worker, args.get("path"))
    known = worker.compression.get("file_versions")
    if not location or not known or known["tree"] != location[0]:
        return args
    spec = runtime.external.get(operation)
    if not spec or "expected_sha256" not in spec[0]["function"]["parameters"].get("properties", {}):
        return args
    if entry := known["files"].get(os.path.normcase(location[1])):
        return {**args, "expected_sha256": entry["sha256"]}
    return args


def _visible(messages, groups, page_ref, content, change_note):
    number, call_id = page_ref
    group = next((group for group in reversed(groups) if group.ref == number), None)
    if not group:
        return False
    return any(
        m.get("role") == "tool" and m.get("tool_call_id") == call_id
        and m.get("content") in (content, change_note + content)
        for m in messages[group.start + 1:group.stop]
    )


def file_context(runtime, worker, call, args, receipt, content, messages):
    """Run after a real authorized operation, before presenting its model view."""
    name = call["name"]
    if name not in {"read", "write", "edit", "write_file", "edit_file"}:
        return content
    value = receipt.get("value")
    if not isinstance(value, dict) or not (location := runtime._file_location(worker, value.get("path"))):
        return content
    tree, path = location
    history = worker.compression.get("file_versions")
    if not history or history["tree"] != tree:
        history = worker.compression["file_versions"] = {"tree": tree, "files": {}}
    files = history["files"]
    key = os.path.normcase(path)
    if name == "read" and value.get("state") == "missing":
        files.pop(key, None)
        return content
    digest = value.get("sha256")
    if not isinstance(digest, str) or len(digest) != 64 or receipt.get("action_result") != "passed":
        return content
    entry = files.get(key)
    changed = entry is not None and entry["sha256"] != digest
    if not entry or changed:
        entry = files[key] = {"path": path, "sha256": digest, "seen": {}}
    if (name != "read" or value.get("format") == "json" or not value.get("text")
            or "start" not in value or "end" not in value):
        return content
    groups = list(exchanges(messages, worker.compression))
    if not groups:
        return content
    page = f'{value["start"]}–{value["end"]}'
    seen = entry["seen"]
    change_note = f"本树文件版本已变为 {digest[:12]}，以本次结果为准。\n"
    if "format" not in args and page in seen and _visible(messages, groups, seen[page], content, change_note):
        notice = (f"已核对本树文件 {digest[:12]}，第 {page} 行未变，沿用第 {seen[page][0]} 组原文。"
                  '需要重新显示时传 format="lines"。')
        if len(notice) < len(content):
            return record_pruned(runtime, worker, call, receipt, content, notice, "unchanged_read")
    seen[page] = [groups[-1].ref, call["id"]]
    return change_note + content if changed else content


def archived_reads(worker, group_refs):
    """Carry only source references into summaries. Never assert a historical file is current."""
    history = worker.compression.get("file_versions")
    if not history:
        return ""
    selected = set(group_refs)
    refs = []
    for entry in history["files"].values():
        pages = [page for page, (ref, _) in entry["seen"].items() if ref in selected]
        if pages:
            refs.append(f'{json.dumps(entry["path"], ensure_ascii=False)}@{entry["sha256"][:12]} L{",".join(pages)}')
    if not refs:
        return ""
    return "\n本树历史读取范围（派工基准 " + history["tree"][1][:12] + "，可能含节选）：" + "、".join(refs)
