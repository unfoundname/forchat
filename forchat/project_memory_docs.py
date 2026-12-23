"""Read project Markdown documents on request from the bound project or accepted version."""
from __future__ import annotations

import codecs
from pathlib import Path
from urllib.parse import unquote

from .atomic_file import open_resolved_file
from .memory_payload import memory_page_length
from .project_input import ordinary_project_file, relative_project_file


_ENTRIES = ("AGENTS.md", "MEMORY.md", "CONTEXT.md", "docs/index.md", "docs/README.md", "README.md")
_MAX_DOC_BYTES = 16_000


def _root(tasks, project_id: str) -> tuple[Path | None, str | None]:
    tasks._project(project_id)
    binding = tasks.binding(project_id) or {}
    version = binding.get("accepted_run_id")
    if version:
        snapshot, _ = tasks.accepted_version(project_id, version)
        return snapshot, version
    source = binding.get("source")
    return (tasks.source_path(source) if source else None), None


def project_cards(tasks, project_id: str) -> dict:
    root, version = _root(tasks, project_id)
    entries = []
    if root is not None:
        for name in _ENTRIES:
            try:
                if ordinary_project_file(root, Path(name)) is not None:
                    entries.append(name)
            except (OSError, RuntimeError):
                continue
    return {"projectId": project_id, "sourceVersion": version, "entrypoints": entries}


def _decode_page(data: bytes, end: int, encoding: str) -> tuple[str, int]:
    if end == len(data):
        return data.decode(encoding, errors="replace"), end
    decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
    text = decoder.decode(data[:end])
    pending, _ = decoder.getstate()
    return text, end - len(pending)


def read_project_markdown(tasks, project_id: str, path: str, *, offset: int = 0) -> dict:
    if not isinstance(path, str) or not path or len(path) > 512:
        raise ValueError("请填入项目内的 Markdown 相对路径")
    if type(offset) is not int or offset < 0:
        raise ValueError("文档续读位置必须是非负整数")
    raw = unquote(path.partition("#")[0], errors="strict")
    root, version = _root(tasks, project_id)
    # Users and Agents pick a project, then address files relative to its root.
    relative = relative_project_file(root, raw) if root and not Path(raw).anchor else None
    if (relative is None or relative.suffix.casefold() not in {".md", ".markdown"}
            or any(part.startswith(".") for part in relative.parts)):
        raise LookupError("找不到可读取的项目 Markdown")
    try:
        with open_resolved_file(lambda: ordinary_project_file(root, relative)) as (_, file, identity):
            if offset > identity.st_size:
                raise ValueError("文档续读位置超出文件范围")
            file.seek(offset)
            data = file.read(_MAX_DOC_BYTES + 1)
    except (OSError, RuntimeError) as exc:
        raise LookupError("找不到可读取的项目 Markdown") from exc
    envelope = {"projectId": project_id, "sourceVersion": version, "path": relative.as_posix()}
    end = min(len(data), _MAX_DOC_BYTES)
    encoding = "utf-8" if offset else "utf-8-sig"
    text, consumed = _decode_page(data, end, encoding)
    fit = memory_page_length(text, {**envelope, "truncated": False, "next_offset": offset + end})
    if fit < len(text):
        # A replacement character may represent several source bytes. Find a real
        # decoder boundary, so a continuation preserves even malformed Markdown.
        lo, hi = 0, end
        while lo < hi:
            mid = (lo + hi + 1) // 2
            prefix, _ = _decode_page(data, mid, encoding)
            if len(prefix) <= fit:
                lo = mid
            else:
                hi = mid - 1
        text, consumed = _decode_page(data, lo, encoding)
    more = consumed < len(data)
    return {**envelope, "text": text, "truncated": more,
            "next_offset": offset + consumed if more else None}
