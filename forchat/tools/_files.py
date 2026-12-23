"""write_file / edit_file 共用的落盘、备份与并发校验逻辑（避免两份实现）。

并发安全的两个要点：

1. **原子写**：先写同目录临时文件，再 `os.replace` 覆盖——读者永远看到旧内容或新内容，
   不会读到写了一半的文件；
2. **乐观并发**：调用方可以带 `expected_sha256` / `expected_mtime`，写前校验；
   不一致就拒绝，并回传当前值，让模型先重读再改。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from ..atomic_file import native_path, write_atomic_bytes, write_atomic_text

BACKUP_DIR = ".forchat-backups"


def file_target(path: str | Path = ".") -> Path:
    """Use the same native spelling for reads, edits, digests and backup paths."""
    from ..isolation import resolve_path

    return Path(native_path(resolve_path(path)))


def file_digest(target: Path) -> str:
    return hashlib.sha256(target.read_bytes()).hexdigest()


def current_state(target: Path) -> dict[str, str | float | None]:
    if not target.is_file():
        return {"sha256": None, "mtime": None}
    stat = target.stat()
    return {"sha256": file_digest(target), "mtime": round(stat.st_mtime, 6)}


def check_expected(
    target: Path, expected_sha256: str = "", expected_mtime: float = 0.0
) -> str | None:
    """校验调用方声明的版本；返回错误文案（None = 通过）。"""
    if not expected_sha256 and not expected_mtime:
        return None
    if not target.is_file():
        return f"错误：预期的文件已不存在 {target}。未写入，用 read 核对路径和现状后再决定是否新建。"
    state = current_state(target)
    if expected_sha256 and state["sha256"] != expected_sha256:
        return (f"错误：文件内容与已知版本不同，可能已被别人修改（sha256 不匹配）。未写入，用 read 补读要改的部分后重试。"
                f"当前 sha256={state['sha256']}")
    if expected_mtime and abs(float(state["mtime"] or 0) - float(expected_mtime)) > 0.002:
        return (f"错误：文件时间与已知版本不同，可能已被别人修改（mtime 不匹配）。未写入，用 read 核对后重试。"
                f"当前 mtime={state['mtime']}")
    return None


def backup_existing(target: Path, root: Path) -> str | None:
    """覆盖前把旧内容备份到 .forchat-backups/<相对路径>，返回备份相对路径。"""
    if not target.is_file():
        return None
    try:
        rel = target.resolve().relative_to(root)
    except ValueError:
        rel = Path(target.name)
    backup = root / BACKUP_DIR / rel
    write_atomic_bytes(backup, target.read_bytes())
    return str(backup.relative_to(root))


class VersionConflict(ValueError):
    """An external writer changed the destination while the replacement was being prepared."""


def write_text(target: Path, content: str, expected_sha256: str, expected_mtime: float) -> tuple[str | None, str]:
    """Return the backup and the exact version published by this operation."""
    root = file_target()
    backup = backup_existing(target, root)
    digest = ""

    def verify(temporary):
        nonlocal digest
        # Hash our staged bytes. Reopening the destination after replace can
        # accidentally acknowledge another program's subsequent write.
        digest = file_digest(temporary)
        # Shell commands and editors do not acquire the cooperative Worker lock.
        if problem := check_expected(target, expected_sha256, expected_mtime):
            raise VersionConflict(problem)

    write_atomic_text(target, content, before_replace=verify)
    return backup, digest
