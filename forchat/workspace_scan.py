"""Shared workspace file selection and cache exclusions."""
from __future__ import annotations

import os
import stat
from collections.abc import Callable
from contextvars import ContextVar
from difflib import get_close_matches
from itertools import islice
from pathlib import Path

from .atomic_file import native_child, open_resolved_file

IGNORED_PARTS = {
    ".git", "__pycache__", ".runs", ".background", ".worktrees", "node_modules",
    ".venv", "venv", ".forchat-backups", ".pytest_cache",
}
MAX_BYTES = 2_000_000
DENY_PARTS = {".env", ".git", ".ssh", ".aws", "id_rsa", "id_ed25519"}
DENY_SUFFIXES = {".pem", ".key", ".p12", ".pfx"}


# A project conversation may see a stricter set than a private worker tree.
# Keep directory listings, direct reads and search on the same selection.
file_selection: ContextVar[Callable[[Path], bool] | None] = ContextVar("file_selection", default=None)


def selected_text(path: Path, *, errors="replace", limit=MAX_BYTES):
    allowed = file_selection.get()
    if allowed is None:
        return path.read_text(encoding="utf-8", errors=errors)
    with open_resolved_file(lambda: path if allowed(path) else None) as (_, stream, info):
        if info.st_size > limit:
            raise ValueError("文件过大，请选择更小的源码文件")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("文件过大，请选择更小的源码文件")
        return data.decode("utf-8", errors=errors)


def protected_path_problem(path: Path) -> str | None:
    if DENY_PARTS.intersection(part.casefold() for part in path.parts):
        return f"敏感路径：{path.name}"
    if path.suffix.lower() in DENY_SUFFIXES:
        return f"敏感文件：{path.name}"
    return None


def visible_entries(directory):
    allowed = file_selection.get()
    for item in directory.iterdir():
        if allowed and not allowed(item):
            continue
        if item.name in IGNORED_PARTS or protected_path_problem(item) or item.resolve() != item:
            continue
        if item.is_file() or item.is_dir():
            yield item.name + ("/" if item.is_dir() else "")


def nearby_files(root, name):
    """Offer only names from the same authorized directory. Never substitute a file."""
    try:
        root = root.resolve()
        location = (root / name).resolve()
        parent = location.parent
        allowed = file_selection.get()
        if (not parent.is_relative_to(root) or protected_path_problem(location)
                or (allowed and not allowed(parent))):
            return []
        directory = parent if allowed else native_child(root, parent)
        if directory:
            names = list(islice(visible_entries(directory), 1000))
            return get_close_matches(location.name, names, n=4, cutoff=0.52)
    except (OSError, ValueError, RuntimeError):
        pass
    return []


def _walk(base: Path, skip_dir: Callable[[str], bool] | None):
    for folder, directories, files in os.walk(base):
        parent = Path(folder)
        visible = []
        for name in directories:
            if name in IGNORED_PARTS or (skip_dir and skip_dir(name)):
                continue
            try:
                info = (parent / name).lstat()
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                visible.append(name)
        directories[:] = visible
        for name in files:
            if name not in IGNORED_PARTS:
                yield parent / name


def iter_files(base: Path, pattern: str = "**/*", max_bytes: int | None = MAX_BYTES,
               *, skip_dir: Callable[[str], bool] | None = None):
    """Ignore cached descendants of base; optionally bound text file size."""
    allowed = file_selection.get()
    parts = Path(pattern).parts
    ignored = IGNORED_PARTS
    if "node_modules" in parts and not any(char in pattern for char in "*?["):
        # An explicit lookup is a single path, not a walk of the dependency cache.
        ignored = ignored - {"node_modules"}
    if Path(pattern).anchor or ".." in parts or ignored.intersection(parts):
        return
    root = base.resolve()
    recursive = parts[:1] == ("**",) and len(parts) > 1 and "**" not in parts[1:]
    tail = str(Path(*parts[1:])) if recursive else ""
    paths = _walk(base, skip_dir) if recursive else base.glob(pattern)
    for path in paths:
        if recursive and pattern != "**/*" and not path.relative_to(base).match(tail):
            continue
        if allowed and not allowed(path):
            continue
        if not path.is_file():
            continue
        # A run workspace commonly lives below .runs/. Ignore descendants of
        # the requested search root, never its absolute ancestor directories.
        parts = path.relative_to(base).parts
        if not recursive and (ignored.intersection(parts) or
                                  (skip_dir and any(skip_dir(name) for name in parts[:-1]))):
            continue
        try:
            resolved = path.resolve()
            if not resolved.is_relative_to(root) or protected_path_problem(resolved):
                continue
            if max_bytes is not None and path.stat().st_size > max_bytes:
                continue
        except OSError:
            continue
        yield path
