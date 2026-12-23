"""grep：按正则搜索项目文本，返回 路径:行号: 内容。"""
from __future__ import annotations

import re

from ..isolation import resolve_path
from ..registry import tool
from ..tool_output import ToolOutput
from ..workspace_scan import iter_files, protected_path_problem, selected_text

_REGEX_ESCAPE = re.compile(r"\\(?:x\{([0-9A-Fa-f]{1,6})\}|[\s\S])")


def _unicode_escape(match: re.Match[str]) -> str:
    digits = match.group(1)
    if digits is not None and (codepoint := int(digits, 16)) <= 0x10FFFF:
        return f"\\U{codepoint:08x}"
    return match.group(0)


@tool(
    parallel_safe=True,
    description="在项目里按正则搜索文本，返回 路径:行号: 内容。"
                "找符号/调用点/报错文案时先用它，不要靠猜路径逐个 read。",
    params={
        "pattern": "Python 正则，例如 'def spawn' 或 'TODO|FIXME'。Unicode 码位也可写成 \\x{1F300}。",
        "path": "搜索起点：目录或单个文件，默认当前目录",
        "include": "只搜匹配的文件名 glob，例如 '*.py'（默认全部）",
        "max_results": "最多返回多少条，默认 100",
    },
)
def grep(
    pattern: str,
    path: str = ".",
    include: str = "",
    max_results: int = 100,
) -> str:
    root = resolve_path()
    base = resolve_path(path)
    if problem := protected_path_problem(base):
        return f"错误：{problem}"
    if base.is_file():
        files = [base]
    elif base.is_dir():
        files = list(iter_files(base, include or "**/*"))
    else:
        return f"错误：路径不存在 -> {base}"
    try:
        if r"\x{" in pattern:
            pattern = _REGEX_ESCAPE.sub(_unicode_escape, pattern)
        regex = re.compile(pattern)
    except re.error as exc:
        return f"错误：不是合法正则：{exc}"

    limit = max(1, int(max_results))
    hits: list[dict] = []
    scanned = 0
    for file in files:
        try:
            text = selected_text(file)
        except (OSError, ValueError):
            continue
        scanned += 1
        for number, line in enumerate(text.splitlines(), 1):
            if regex.search(line):
                target = file.relative_to(root) if file.is_relative_to(root) else file
                hits.append({"path":str(target),"line":number,"text":line.strip()[:200]})
                if len(hits) >= limit:
                    break
        if len(hits) >= limit:
            break

    value = {"matches":hits,"scanned":scanned,"truncated":len(hits)>=limit}
    if not hits:
        return ToolOutput(f"（搜索根 {base}：扫描 {scanned} 个文件，无匹配）", value)
    header = f"（扫描 {scanned} 个文件，命中 {len(hits)} 条{'，已截断' if len(hits) >= limit else ''}）"
    body = "\n".join(f"{row['path']}:{row['line']}: {row['text']}" for row in hits)
    return ToolOutput(header + "\n" + body, value)
