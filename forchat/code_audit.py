"""Read-only, resumable static review of a bound project's local Git sources."""
from __future__ import annotations

import ast
import hashlib
import json
import os
import stat
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath
from typing import Any

from .background_jobs import JobArtifact, JobStep
from .code_review_checks import review_notices
from .project_input import excluded_input_name, git_entries, git_project_root

_SUFFIXES = {
    ".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte",
    ".go", ".rs", ".java", ".kt", ".c", ".cpp", ".h", ".hpp", ".cs", ".swift",
    ".rb", ".php", ".sh", ".ps1", ".sql",
}
_MAX_SOURCE_BYTES = 1024 * 1024
_BATCH_SIZE = 8
_EXAMPLE_LIMIT = 160
_RULES = {
    "possible-secret": "疑似硬编码凭据",
    "python-syntax": "Python 语法问题",
    "debug-statement": "调试输出线索",
    "todo": "待办标记",
    "long-line": "过长的代码行",
}


def _plain(path: Path, kind: Callable[[int], bool]) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return kind(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _source_path(root: Path, name: str) -> Path | None:
    rel = PurePosixPath(name)
    if (
        "\\" in name
        or rel.is_absolute()
        or rel.as_posix() != name
        or any(part.startswith(".") or ":" in part or excluded_input_name(part) for part in rel.parts)
        or rel.suffix.lower() not in _SUFFIXES
    ):
        return None
    path = root.joinpath(*rel.parts)
    try:
        if path.resolve(strict=True) != path:
            return None
        if not _plain(path, stat.S_ISREG):
            return None
    except (OSError, RuntimeError):
        return None
    return path


def _sources(root: Path) -> list[str]:
    return sorted(path.as_posix() for path in git_entries(root) or () if path.suffix.lower() in _SUFFIXES)


def _bytes(root: Path, name: str) -> bytes | None:
    path = _source_path(root, name)
    if path is None:
        return None
    try:
        with path.open("rb") as source:
            approved = _source_path(root, name)
            if approved is None or not os.path.samestat(os.fstat(source.fileno()), approved.stat()):
                return None
            data = source.read(_MAX_SOURCE_BYTES + 1)
        return data if len(data) <= _MAX_SOURCE_BYTES else None
    except OSError:
        return None


def _json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _prepare(root: Path, title: str) -> dict:
    files = []
    for name in _sources(root):
        data = _bytes(root, name)
        if data is not None:
            files.append({"path": name, "sha256": _digest(data)})
    if not files:
        raise ValueError("找不到可审计的 Git 源码文件")
    return {
        "files": files, "revision": _digest(_json(files)), "cursor": 0,
        "skipped": [], "counts": {}, "examples": {}, "title": title,
    }


def _inspect(name: str, data: bytes) -> Iterator[tuple[str, int]]:
    text = data.decode("utf-8", errors="replace")
    for notice in review_notices(text):
        yield notice.rule, notice.line
    if name.endswith((".py", ".pyi")):
        try:
            ast.parse(text, filename=name)
        except (SyntaxError, ValueError) as error:
            yield "python-syntax", getattr(error, "lineno", None) or 1


def _scan_batch(root: Path, state: dict) -> None:
    files = state["files"]
    end = min(state["cursor"] + _BATCH_SIZE, len(files))
    counts = Counter(state["counts"])
    examples = state["examples"]
    for entry in files[state["cursor"]:end]:
        name = entry["path"]
        data = _bytes(root, name)
        if data is None or _digest(data) != entry["sha256"]:
            state["skipped"].append(name)
            continue
        for rule, line in _inspect(name, data):
            counts[rule] += 1
            rows = examples.setdefault(rule, [])
            if len(rows) < _EXAMPLE_LIMIT:
                rows.append({"path": name, "line": line, "rule": rule})
    state["cursor"] = end
    state["counts"] = dict(counts)


def _report(state: dict) -> tuple[dict, tuple[JobArtifact, ...]]:
    total = len(state["files"])
    skipped = state["skipped"]
    counts = state["counts"]
    findings = sum(counts.values())
    title = state.get("title", "ForChat 代码审计")
    summary = f"处理 {total} 个源码文件，记录 {findings} 条静态检查线索。"
    if skipped:
        summary += f"其中 {len(skipped)} 个文件在审计期间变动或无法读取，已跳过。"
    result = {
        "title": title,
        "summary": summary,
        "scanned": total - len(skipped),
        "total": total,
        "skipped": len(skipped),
        "findings": findings,
        "source_revision": state["revision"],
        "rules": [{"id": key, "name": title, "count": counts.get(key, 0)} for key, title in _RULES.items()],
    }
    lines = [
        f"# {title}", "", summary, "",
        "源文件索引记录了本次检查的源码和开工时的文件版本。",
        "疑似凭据项需要人工复核。报告只保留路径与行号。", "",
        f"源码索引 SHA-256 `{state['revision']}`", "",
        "| 检查项 | 线索数 |", "| --- | ---: |",
    ]
    lines.extend(f"| {title} | {counts.get(key, 0)} |" for key, title in _RULES.items())
    for rule, title in _RULES.items():
        examples = state["examples"].get(rule, [])
        if not examples:
            continue
        lines.extend(("", f"## {title}", ""))
        lines.extend(f"- `{row['path']}:{row['line']}`" for row in examples[:20])
        if counts[rule] > 20:
            lines.extend(("", "更多取样见 `findings.json`。"))
    if skipped:
        lines.extend(("", "## 跳过的变动文件", ""))
        lines.extend(f"- `{name}`" for name in skipped[:50])
    return result, (
        JobArtifact("report.md", "text/markdown", ("\n".join(lines) + "\n").encode("utf-8")),
        JobArtifact("findings.json", "application/json", _json({
            **result, "examples": state["examples"], "skipped_files": skipped,
            "example_limit_per_rule": _EXAMPLE_LIMIT,
        })),
        JobArtifact("source-index.json", "application/json", _json({
            "sha256": state["revision"], "files": state["files"],
        })),
    )


def step(payload: dict, checkpoint: dict) -> JobStep:
    """Process one batch of pinned files after recording the source index."""
    root = git_project_root(payload.get("repo"))
    if root is None:
        raise ValueError("代码审计需要已绑定的本地 Git 项目目录")
    if not checkpoint:
        name = " ".join(str(payload.get("project_name") or root.name).split())[:100]
        prepared = _prepare(root, f"{name} 代码审计")
        return JobStep(prepared, 0, len(prepared["files"]), "已冻结源码索引，准备检查")

    state = checkpoint
    _scan_batch(root, state)
    total = len(state["files"])
    if state["cursor"] < total:
        return JobStep(state, state["cursor"], total, f"已检查 {state['cursor']} / {total} 个文件")
    result, artifacts = _report(state)
    return JobStep(state, total, total, "报告和证据已生成", done=True, result=result, artifacts=artifacts)
