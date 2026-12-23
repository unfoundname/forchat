"""read 工具：读文本文件，返回带行号的片段（支持 offset/limit）。"""
from __future__ import annotations

import json
from hashlib import sha256
from io import StringIO
from pathlib import Path
from subprocess import SubprocessError

from ..isolation import resolve_path, workspace
from ..primitives.program_data import MAX_TEXT
from ..primitives.runtime_artifacts import artifact_readback
from ..primitives.runtime_tool_pipeline import program_query
from ..registry import tool
from ..text import read_page_marker
from ..tool_output import ToolOutput
from ..workspace_scan import file_selection, nearby_files, selected_text, visible_entries
from ..worktree import GitWorktreeFactory
from ._files import file_target

DEFAULT_LIMIT = 300
JSON_RESULT_LIMIT = 10_000


@tool(
    parallel_safe=True,
    description="读取本地文本文件内容，返回带行号的文本。传目录时列出该层可见文件和子目录。"
                "大文件用 offset/limit 分段读（offset 从 1 开始）。"
                "已读的当前版本可直接沿用。需要再次显示原文时显式传 format，精确替换可选 json。",
    params={
        "path": "工作区相对路径，例如 main.py；运行附件使用自己的命令取证、自己写入或直属上级派工明确提供的完整 artifacts 路径",
        "offset": "起始行号（1 开始），默认 1",
        "limit": "最多读多少行，默认 300",
        "format": "lines（默认，带行号）或 json（含 text、complete）。超长 JSON 页按 next_offset 继续读。",
    },
)
def read(path: str, offset: int = 1, limit: int = DEFAULT_LIMIT, format: str = "lines") -> str:
    if format not in ("lines", "json"):
        return "错误：format 必须是 lines 或 json"
    bound = artifact_readback.get()
    digest = None
    if bound is not None and bound[0] == path:
        if bound[1] is None:
            return "错误：无法补读该运行附件，请核对本次派工的授权路径与原始版本。"
        lines = StringIO(bound[1], newline=None).readlines()
    else:
        page = _workspace_lines(path, format, offset, limit)
        if isinstance(page, str):
            return page
        lines, digest = page
    output = _read_lines(path, lines, offset, limit, format)
    if digest and isinstance(output, ToolOutput):
        output.value.update(path=path, sha256=digest)
    if format == "lines" and Path(path) == Path(".git/HEAD") and lines == ["ref: refs/heads/.invalid\n"]:
        # Reftable repositories have a placeholder HEAD file. Preserve the literal line.
        page=output.value
        try:
            commit, branch = GitWorktreeFactory.position(workspace())
            output += f"Git 使用 reftable，当前分支 {branch}，提交 {commit}。"
        except (OSError, RuntimeError, ValueError, SubprocessError):
            output += "Git 分支指针为占位符，当前提交不可用。"
        output=ToolOutput(output,page)
    return output


def _missing(path):
    choices = nearby_files(workspace(), path)
    hint = ("。同目录相近名称 " + "、".join(choices)) if choices else ""
    text = f"错误：文件不存在 -> {path}（相对路径基于 {workspace()}）" + hint
    return ToolOutput(text, {"state":"missing", "path":path, "text":"", "complete":False,
                             "suggestions":choices})


def _workspace_lines(path, format, offset, limit):
    allowed = file_selection.get()
    target = resolve_path(path) if allowed else file_target(path)
    try:
        if allowed and not allowed(target):
            return "错误：文件不在当前项目的可读范围内"
        if target.is_dir():
            entries = [name + "\n" for name in visible_entries(target)]
            listing = _read_lines(path, sorted(entries, key=str.casefold) or ["（空目录）\n"], offset, limit, format)
            if format == "json":
                return listing
            return ToolOutput(f"（{path} 是目录，以下为当前层。递归搜索可用 glob。）\n" + listing,listing.value)
        errors = "strict" if format == "json" else "replace"
        if allowed:
            text = selected_text(target, errors=errors, limit=4 * 1024 * 1024)
            return StringIO(text, newline=None).readlines(), None
        # Hash the exact bytes we decoded. A second open can see a different
        # revision, and universal newline translation changes the digest.
        data = target.read_bytes()
        digest = sha256(data).hexdigest()
        text = data.decode("utf-8", errors=errors)
        return StringIO(text, newline=None).readlines(), digest
    except FileNotFoundError:
        return _missing(path)
    except UnicodeDecodeError:
        return f"错误：{path} 不是可完整解码的 UTF-8 文本"
    except (OSError, RuntimeError) as exc:
        return f"错误：读取失败 {path}: {exc}"


def _page(lines,offset,limit):
    start = max(1, int(offset))
    count = max(1, int(limit))
    end = min(len(lines), start - 1 + count)
    shown = lines[start - 1:end]
    return shown, {"start":start, "end":end, "total":len(lines), "text":"".join(shown), "complete":start==1 and end==len(lines)}


def _read_lines(path, lines, offset, limit, format):
    shown,value = _page(lines,offset,limit)
    start,end=value["start"],value["end"]
    if format == "json":
        result = json.dumps({"text": value["text"], "complete": value["complete"]},
                            ensure_ascii=False)
        # A program receives a bounded data page and filters it locally. Only
        # the model-facing representation must fit inside a single tool reply.
        budget = MAX_TEXT - 512 if program_query() else JSON_RESULT_LIMIT
        if len(result) > budget:
            remaining = budget - 96
            count = 0
            for line in shown:
                remaining -= len(json.dumps(line,ensure_ascii=False)) - 2
                if remaining < 0:
                    break
                count += 1
            if not count:
                hint = "请先分割长行。" if program_query() else "请用 run_code 读取该行并选取需要的字符。"
                return f"错误：第 {start} 行超过单页容量。limit 按行计数，缩小到 1 仍无法完整返回。{hint}"
            _,value = _page(lines,start,count)
            value["next_offset"] = start + count
            result = json.dumps({k:value[k] for k in ("text","complete","next_offset")},ensure_ascii=False)
        return ToolOutput(result, {**value,"format":"json"})
    if not lines:
        return ToolOutput(f"（空文件：{path}）",value)
    if start > len(lines):
        return ToolOutput(f"（已到文件末尾，共 {len(lines)} 行。请求从第 {start} 行开始，未读取到内容。）",value)
    body = "".join(f"{i:>4} | {line}" for i, line in enumerate(shown, start))
    if end < len(lines):
        body += read_page_marker(len(lines),start,end)
    return ToolOutput(body,value)
