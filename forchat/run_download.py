"""Stream an existing run attachment or a declared delivery file."""
from __future__ import annotations

import hashlib
import re
from contextlib import ExitStack
from functools import partial
from tempfile import SpooledTemporaryFile
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .atomic_file import open_resolved_file
from .primitives.run_delivery import delivery_file


def run_download(handler, manager, parts) -> None:
    try:
        location = [unquote(part, errors="strict") for part in [parts[2], *parts[4:]]]
    except UnicodeDecodeError:
        location = []
    valid = location and all(part and part not in (".", "..")
                             and not any(c in part for c in "/\\:\0") for part in location)
    resolve = expected = filename = None
    if valid:
        run_id, *path = location
        name = "/".join(path)
        root = manager.runs_root.resolve() / run_id
        if not run_id.startswith(".") and root.resolve() == root and root.is_dir():
            if parts[3] == "artifacts":
                resolve = partial(manager.artifact_path, run_id, name)
            else:
                graph = manager.graph(run_id, timeline=True) or {}
                delivery = graph.get("delivery") or {}
                declared = {item["location"]: item.get("sha256") for item in delivery.get("files", [])}
                if name == delivery.get("report_file") and (expected := delivery.get("report_sha256")):
                    report_source = delivery.get("report_source") or name
                    resolve = partial(delivery_file, root, report_source)
                    filename = name
                elif name in declared:
                    resolve = partial(delivery_file, root, name)
                    expected = declared.get(name)
    path = getattr(handler, "path", None)
    if resolve is not None and parts[3] == "delivery-files" and isinstance(path, str):
        pins = parse_qs(urlsplit(path).query, keep_blank_values=True).get("sha256", [])
        if pins:
            if len(pins) != 1 or not re.fullmatch(r"[a-fA-F0-9]{64}", pins[0]):
                handler._json(400, {"error": "无效的 SHA-256"})
                return
            pinned = pins[0].lower()
            if expected and expected != pinned:
                handler._json(409, {"error": "文件已变化，与记录的 SHA-256 不符"})
                return
            expected = pinned
    download_file(handler, resolve, expected, filename=filename)


def download_file(handler, resolve, expected=None, *, media_type="application/octet-stream", inline=False,
                  max_bytes=None, private=False, filename=None):
    """Serve the exact file resolved by the caller's artifact policy."""
    if resolve is None:
        handler._json(404, {"error": "artifact not found"})
        return
    with ExitStack() as files:
        try:
            target, handle, identity = files.enter_context(open_resolved_file(resolve))
        except (OSError, RuntimeError, ValueError):
            handler._json(404, {"error": "artifact not found"})
            return
        size = identity.st_size
        if max_bytes is not None and size > max_bytes:
            handler._json(413, {"error": "文件超过预览大小上限。"})
            return
        preview = office_requested(handler)
        if preview:
            from .office_preview import MAX_OFFICE_INPUT
            if size > MAX_OFFICE_INPUT:
                handler._json(413, {"error": "文件太大，请下载后查看。"})
                return
        if expected:
            # Bind both the hash and the response to the same exact bytes.
            verified = files.enter_context(SpooledTemporaryFile(max_size=1024 * 1024))
            digest = hashlib.sha256()
            for chunk in _chunks(handle, size):
                digest.update(chunk)
                verified.write(chunk)
            if verified.tell() != size or digest.hexdigest() != expected:
                handler._json(409, {"error": "文件已变化，与记录的 SHA-256 不符"})
                return
            handle = verified
            handle.seek(0)
        if preview:
            office_preview_response(handler, target.name, handle.read(MAX_OFFICE_INPUT + 1))
            return
        download_headers(handler, filename or target.name, size, media_type, inline=inline, private=private)
        try:
            sent = 0
            for chunk in _chunks(handle, size):
                handler.wfile.write(chunk)
                sent += len(chunk)
            if sent != size:
                handler.close_connection = True
        except (BrokenPipeError, ConnectionResetError):
            handler.close_connection = True


def office_requested(handler) -> bool:
    """Office decoding shares the original artifact's authorization and integrity checks."""
    path = getattr(handler, "path", None)
    return isinstance(path, str) and parse_qs(urlsplit(path).query).get("preview") == ["office"]


def office_preview_response(handler, name: str, data: bytes) -> None:
    from .office_preview import MAX_OFFICE_INPUT, OfficePreviewError, office_preview

    if len(data) > MAX_OFFICE_INPUT:
        handler._json(413, {"error": "文件太大，请下载后查看。"})
        return
    try:
        result = office_preview(name, data)
    except OfficePreviewError:
        handler._json(422, {"error": "这份文件暂时无法在应用内打开。"})
        return
    handler._json(200, result)


def download_headers(handler, filename, size, media_type, *, inline=False, private=False):
    handler.send_response(200)
    handler.send_header("Content-Type", media_type)
    handler.send_header("Content-Length", str(size))
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Cache-Control", "private, no-store")
    if private:
        handler.send_header("Cross-Origin-Resource-Policy", "same-origin")
    disposition = "inline" if inline else "attachment"
    handler.send_header("Content-Disposition", f"{disposition}; filename*=UTF-8''{quote(filename, safe='')}")
    handler.end_headers()


def _chunks(handle, remaining):
    while remaining:
        chunk = handle.read(min(131072, remaining))
        if not chunk:
            break
        yield chunk
        remaining -= len(chunk)
