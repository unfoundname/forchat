"""File boundaries shared by workflow inspection and draft creation."""
from __future__ import annotations

import stat
from os import stat_result
from pathlib import Path

from .policy import DENY_PARTS, DENY_SUFFIXES
from .workspace_scan import IGNORED_PARTS


def protected_workflow_file_part(name: str) -> bool:
    lower = name.lower()
    return (
        lower.startswith(".") or lower in IGNORED_PARTS or lower in DENY_PARTS
        or Path(lower).suffix in DENY_SUFFIXES or ":" in lower
    )


def workflow_file_stat(path: Path) -> stat_result:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("工作流包中的链接和重解析点不可用于查看或创建草稿。")
    return info


def workflow_package_file(root: Path, relative: Path) -> Path:
    if (
        relative.anchor or not relative.parts
        or any(protected_workflow_file_part(part) for part in relative.parts)
    ):
        raise ValueError("文件必须是工作流包内的非受保护文件。")
    if not stat.S_ISDIR(workflow_file_stat(root).st_mode):
        raise ValueError("工作流包必须是普通目录。")
    directory = root.resolve()
    for part in relative.parts[:-1]:
        directory /= part
        if not stat.S_ISDIR(workflow_file_stat(directory).st_mode):
            raise ValueError("工作流包文件的父路径必须是普通目录。")
    path = directory / relative.name
    info = workflow_file_stat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        raise ValueError("工作流包文件必须是无硬链接的普通文件。")
    return path
