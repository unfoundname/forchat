"""Worker-local exchange numbers and complete assistant/result groups."""
from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256

from .runtime_images import attached_captures, has_image, image_fingerprint, image_urls

COMPRESS_SPEC = {
    "type": "function",
    "function": {
        "name": "compress",
        "description": (
            "把已用完的历史分段摘要化。传 {} 只列可用编号，按清单一次传多个 ranges，"
            "每段含首尾编号和你写的 summary。保留结论、路径、未决事项和证据位置。"
            "编号指整次助手回复及全部工具结果，不含用户指令。传 archive 回查本人的原文，加 ref 只取指定交互。"
            "不能代替执行、验收或 report。"),
        "parameters": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "ranges": {"type": "array", "minItems": 1, "items": {
                    "type": "object", "additionalProperties": False, "required": ["start", "end", "summary"],
                    "properties": {
                        "start": {"type": "integer", "minimum": 1},
                        "end": {"type": "integer", "minimum": 1, "description": "含此编号。只压一项时与 start 相同。"},
                        "summary": {"type": "string", "minLength": 1},
                    }}},
                "result": {"type":"string","description":"回查大段工具结果的原文编号，可搭配 offset，不与 archive 混用。"},
                "archive": {"type": "integer", "minimum": 1, "description": "回执中的本 Worker 归档编号。"},
                "ref": {"type": "integer", "minimum": 1, "description": "与 archive 一起传，用压缩前的交互编号定位一组。"},
                "offset": {"type": "integer", "minimum": 0, "description": "回查起始字符，按上页提示续读。"},
            },
        },
    },
}


@dataclass(frozen=True)
class Exchange:
    ref: int
    start: int
    stop: int
    calls: tuple
    complete: bool

    def indices(self):
        return range(self.start, self.stop)


def exchanges(messages, layout):
    """IDs survive cuts and follow-ups, even for providers that reuse tool-call IDs."""
    kept = layout.get("kept", [])
    next_ref = layout.get("next", 1)
    ordinal = 0
    for first, item in enumerate(messages):
        if item.get("role") != "assistant":
            continue
        calls = tuple(item.get("tool_calls") or ())
        ids = [call.get("id") for call in calls]
        end = first + 1
        while end < len(messages) and messages[end].get("role") == "tool":
            end += 1
        actual = [msg.get("tool_call_id") for msg in messages[first + 1:end]]
        valid = (all(isinstance(i, str) and i for i in ids + actual)
                 and len(set(ids)) == len(ids) == len(actual) and set(ids) == set(actual))
        ref = kept[ordinal] if ordinal < len(kept) else next_ref + ordinal - len(kept)
        yield Exchange(ref, first, end, calls, valid)
        ordinal += 1


def retain_numbers(layout, groups, removed):
    layout["kept"] = [g.ref for g in groups if g.start not in removed]
    layout["next"] = max(layout.get("next", 1), max((g.ref for g in groups), default=0) + 1)


def transient_key(message):
    if has_image(message):
        return image_fingerprint(image_urls(message))
    return sha256(str(message.get("content", "")).encode("utf-8", "replace")).hexdigest()


def retired_indices(messages, layout):
    """Only retire previously recorded host menus and detached screenshots, never free-form instructions."""
    pending = set(layout.get("transient", []))
    if pending:
        for i, message in enumerate(messages):
            if i >= 2 and message.get("role") == "user" and transient_key(message) in pending:
                yield i


def sanitize_tool_messages(messages: list[dict], layout=None) -> int:
    """Discard malformed groups locally, never a valid earlier call with a reused ID."""
    skip: set[int] = set()
    loose = 0
    positions = {i for i, m in enumerate(messages) if m.get("role") == "tool"}
    groups = list(exchanges(messages, layout or {}))
    for group in groups:
        positions.difference_update(range(group.start + 1, group.stop))
        if group.complete:
            continue
        skip.update(range(group.start + 1, group.stop))
        request = messages[group.start]
        if request.get("tool_calls"):
            request.pop("tool_calls")
            if not request.get("content"):
                skip.add(group.start)
        loose += 1
    if skip or positions:
        if layout is not None:
            retain_numbers(layout, groups, skip)
        messages[:] = [msg for i, msg in enumerate(messages) if i not in skip and i not in positions]
    return loose + len(positions)


def select_ranges(messages, layout, requested):
    """Resolve the entire selection against one pre-call view before changing anything."""
    if not isinstance(requested, list) or not requested:
        raise ValueError("ranges 需要至少一段，传 {} 可列出当前可用编号。")
    groups = [g for g in exchanges(messages, layout) if g.start >= 2 and g.complete]
    by_ref = {g.ref: g for g in groups}
    selected = []
    for entry in requested:
        if not isinstance(entry, dict) or set(entry) != {"start", "end", "summary"}:
            raise ValueError("每一段只填 start、end、summary。")
        start, end, summary = entry["start"], entry["end"], entry["summary"]
        if type(start) is not int or type(end) is not int or start > end:
            raise ValueError("首尾编号应为正整数且 start 不大于 end。")
        if start not in by_ref or end not in by_ref:
            raise ValueError("首尾编号必须对应未压缩的已完成交互，传 {} 查看可用范围。")
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("summary 需要填写这一段的实际摘要。")
        selected.append((start, end, summary.strip()))
    selected.sort()
    if any(a[1] >= b[0] for a, b in zip(selected, selected[1:])):
        raise ValueError("压缩范围不能重叠。")
    return [(tuple(i for g in groups if lo <= g.ref <= hi for i in g.indices()), summary)
            for lo, hi, summary in selected]

def exchange_volume(messages, group, measure):
    return (sum(measure(messages[i]) for i in group.indices())
            + sum(measure(messages[i]) for i in attached_captures(messages, group)))


def range_menu(messages, layout, measure):
    """Expose short, stable range hints only on demand or at a growth milestone."""
    rows = []
    batch: list[Exchange] = []
    volume = 0
    for g in exchanges(messages, layout):
        if g.start < 2 or not g.complete:
            continue
        if batch and (g.ref > batch[-1].ref + 1 or len(batch) >= 12 or volume >= 32000):
            rows.append(_describe(batch, volume))
            batch = []
            volume = 0
        batch.append(g)
        volume += exchange_volume(messages, g, measure)
    if batch:
        rows.append(_describe(batch, volume))
    if not rows:
        return "暂无已完成的可压缩交互。"
    return ("可压缩交互编号（首尾均含，可细分，指令、参考图和待验图保留）：\n" + "\n".join(rows)
            + '\n只选已用完的部分。用 compress({"ranges":[{"start":起点,"end":终点,"summary":"结论及下一步"}]})。')


def _describe(groups, volume):
    names: dict[str, int] = {}
    anchors: list[str] = []
    for g in groups:
        for c in g.calls:
            fn = c.get("function", {})
            name = str(fn.get("name") or "?")
            names[name] = names.get(name, 0) + 1
            if len(anchors) < 2 and name in ("read", "write", "edit", "browser"):
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (TypeError, ValueError, RecursionError):
                    continue
                if isinstance(args, dict) and isinstance(path := args.get("path"), str) and path:
                    base = path.replace("\\", "/").split("/")[-1]
                    anchors.append(f"#{g.ref} {json.dumps(base[:42], ensure_ascii=False)}")
    label = " ".join(f"{k}×{v}" for k, v in names.items()) or "文本"
    return f"{groups[0].ref}–{groups[-1].ref} 约{volume}字符 {label} {' '.join(anchors)}".rstrip()
