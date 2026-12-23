"""HTTP read routes for project versions and their verified artifacts."""
from __future__ import annotations

from subprocess import TimeoutExpired

from .project_preview_catalog import COMMIT
from .project_versions import is_version_run
from .run_download import download_file


_IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".webp": "image/webp", ".gif": "image/gif"}
_TEXT_SUFFIXES = {".md", ".txt", ".json", ".log", ".csv"}


def versions_get(handler, path, previews) -> bool:
    parts = path.strip("/").split("/")
    if parts[:1] != ["projects"] or parts[2:3] != ["versions"] or len(parts) not in (3, 6):
        return False
    try:
        if len(parts) == 3:
            handler._json(200, previews.inventory(parts[1]))
        else:
            _version_artifact(handler, previews, parts)
    except LookupError as exc:
        handler._json(404, {"error": str(exc)})
    except (OSError, RuntimeError, ValueError, TimeoutExpired) as exc:
        handler._json(400, {"error": str(exc)[:240]})
    return True


def _version_artifact(handler, previews, parts) -> None:
    _, project_id, _, identity, action, position = parts
    if (action != "artifacts" or not (COMMIT.fullmatch(identity) or is_version_run(identity))
            or not position.isascii() or not position.isdigit() or len(position) > 2):
        raise LookupError("找不到该版本的产物")
    index = int(position)
    found = previews.catalog.artifact_for_version(project_id, identity, index)
    if found is None:
        raise LookupError("找不到该版本的产物")

    def resolve():
        current = previews.catalog.artifact_for_version(project_id, identity, index)
        return current.path if current == found else None

    suffix = found.path.suffix.lower()
    media_type = _IMAGE_TYPES.get(suffix) if found.kind == "image" else None
    if found.kind in ("text", "report") and suffix in _TEXT_SUFFIXES:
        media_type = "text/plain; charset=utf-8"
    download_file(handler, resolve, found.sha256, media_type=media_type or "application/octet-stream",
                  inline=media_type is not None, private=is_version_run(identity))
