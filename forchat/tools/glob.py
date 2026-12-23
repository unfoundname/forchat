"""glob：按通配符列出文件路径（找文件用，不要逐层列目录）。"""
from __future__ import annotations

import re
from pathlib import Path

from ..isolation import resolve_path
from ..registry import tool
from ..tool_output import ToolOutput
from ..workspace_scan import IGNORED_PARTS, iter_files


@tool(
    parallel_safe=True,
    description="按 glob 模式列出文件路径，例如 '**/*.py' 或 'examples/**/*.json'。"
                "不确定文件在哪时先用它，再用 read/grep。",
    params={
        "pattern": "glob 模式，例如 '**/*.py' 或 '*/{package.json,pnpm-lock.yaml}'",
        "path": "搜索起点目录，默认当前目录",
        "max_results": "最多返回多少条，默认 200",
    },
)
def glob(pattern: str, path: str = ".", max_results: int = 200) -> str:
    root = resolve_path()
    base = resolve_path(path)
    if not base.is_dir():
        if base.is_file():
            return f"错误：搜索起点是文件，请将 path 改为其父目录并用 pattern 匹配文件名。当前路径 {base}"
        return (f"错误：搜索起点目录不存在 -> {base}。省略 path 可在当前工作目录搜索。"
                "指定其他工作树时，请使用包含运行与工作树层级的完整项目相对路径。")

    limit = max(1, int(max_results))
    alternatives = re.search(r"\{([^{}]*,[^{}]*)\}", pattern)
    patterns = [pattern]
    if alternatives:
        choices = alternatives[1].split(",")
        if len(choices) > 32 or any(not choice for choice in choices):
            return "错误：单组 glob 备选项需要 1–32 个非空模式"
        patterns = [pattern[:alternatives.start()] + choice + pattern[alternatives.end():] for choice in choices]
    matches: set[str] = set()
    for search in patterns:
        if Path(search).name == "**":
            search = (Path(search) / "*").as_posix()
        for file in iter_files(base, search, max_bytes=None):
            matches.add(str(file.relative_to(root)) if file.is_relative_to(root) else str(file))
            if len(matches) >= limit:
                break
        if len(matches) >= limit:
            break

    value = {"paths":sorted(matches), "truncated":len(matches)>=limit}
    if not matches:
        skipped = IGNORED_PARTS.intersection(Path(pattern).parts)
        if skipped and any(char in pattern for char in "*?["):
            return ToolOutput(f"（搜索默认跳过 {'、'.join(sorted(skipped))}，请用 path 指定有权访问的具体目录，再填相对模式。）", value)
        return ToolOutput(f"（搜索根 {base}：没有匹配 {pattern} 的文件）", value)
    truncated = "，已截断" if len(matches) >= limit else ""
    search_hint = f"，搜索根 {base}，相对路径以工作区根 {root} 为基准" if Path(path).is_absolute() else ""
    header = f"（命中 {len(matches)} 个文件{truncated}{search_hint}）"
    return ToolOutput(header + "\n" + "\n".join(value["paths"]), value)
