"""文本长度裁剪：保留头尾，明确标记被截断的字符数。"""
from __future__ import annotations

import re

TOOL_RESULT_CONTEXT_CHARS = 12000


def clip_text(text: str, limit: int, label: str = "输出") -> str:
    """把 text 裁到约 limit 字符，保留头 2/3、尾 1/3，不静默丢中间。"""
    if limit <= 0:
        return ""
    text = str(text or "")
    if len(text) <= limit:
        return text
    head = max(1, limit * 2 // 3)
    tail = max(0, limit - head)
    removed = len(text) - head - tail
    marker = f"\n...（{label}中间 {removed} 字符已截断，保留头尾）...\n"
    return text[:head] + marker + (text[-tail:] if tail else "")


def read_page_marker(total:int, start:int, end:int) -> str:
    return f"\n...（共 {total} 行，本次显示 {start}-{end}；用 offset/limit 继续读）"


def read_page(text):
    if not isinstance(text,str):
        return None
    match=re.search(r"\n\.\.\.（共 (\d{1,10}) 行，本次显示 (\d{1,10})-(\d{1,10})；用 offset/limit 继续读）\Z",text[-120:])
    if match:
        return tuple(map(int,match.groups()))
    return None
