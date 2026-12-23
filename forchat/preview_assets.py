"""Limit offline page rendering to ordinary presentation assets in one directory."""
from __future__ import annotations

import mimetypes
from pathlib import Path

from .atomic_file import ordinary_project_file, read_regular_file
from .check_specs import relative_check_path
from .workspace_scan import IGNORED_PARTS, protected_path_problem

_STATIC = {".html", ".htm", ".css", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".woff", ".woff2"}
_SCRIPTED = _STATIC | {".js", ".mjs", ".json", ".ico", ".avif", ".ttf"}
_PRIVATE = IGNORED_PARTS | {"forchat-input", "artifacts", "checks", "tests"}


def preview_asset(directory: Path, name: str, *, scripted: bool) -> bytes | None:
    path = Path(name)
    if (not relative_check_path(name) or any(c in name for c in "\\:\x00")
            or any(part.startswith(".") or part.casefold() in _PRIVATE for part in path.parts)
            or protected_path_problem(path) or path.suffix.lower() not in (_SCRIPTED if scripted else _STATIC)):
        return None
    target = ordinary_project_file(directory, path)
    return read_regular_file(target, 16 * 1024 * 1024) if target is not None else None


def asset_mime(name):
    if name.lower().endswith((".js", ".mjs")):
        return "application/javascript"
    return mimetypes.guess_type(name)[0] or "application/octet-stream"
