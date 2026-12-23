"""Revision-checked writes to editable project sources, never to a version or an artifact."""

from __future__ import annotations

import codecs
import hashlib
import os
import re
import stat
from pathlib import Path

from .atomic_file import ordinary_project_directory, read_regular_file, write_atomic_bytes
from .project_input import git_project_root, relative_project_file
from .project_source_http import visible_project_file
from .worktree import git_at

LIMIT = 4 * 1024**2
_EOL = {"\n": "LF", "\r\n": "CRLF", "\r": "CR"}


class WorkspaceConflict(ValueError):
    """A working file or Git state changed since the owner's last read."""


def project_path(root, name):
    path = relative_project_file(root, name) if isinstance(name, str) else None
    if (
        not path
        or path.as_posix() != name
        or path.parts[0].casefold() == "forchat-input"
        or any(ch in name for ch in '<>"|?*')
    ):
        raise ValueError("请选择工作目录内可编辑的普通相对路径。")
    return path


def _load(root, relative):
    try:
        path = visible_project_file(root, relative)
    except FileNotFoundError:
        path = None
    if not path:
        raise LookupError("文件已移动、已删除，或不在当前项目的可编辑范围中。")
    content = read_regular_file(path, LIMIT)
    if content is None:
        raise ValueError("仅支持编辑 4 MiB 以内的普通文本文件。")
    return path, content, hashlib.sha256(content).hexdigest()


def _decode(data):
    bom, encoding = b"", "utf-8"
    for marker, codec in [
        (codecs.BOM_UTF8, "utf-8"),
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
    ]:
        if data.startswith(marker):
            bom, encoding = marker, codec
            break
    try:
        text = data[len(bom) :].decode(encoding)
    except UnicodeDecodeError:
        raise ValueError("当前文件不是 UTF-8 或带 BOM 的 UTF-16 文本。") from None
    if "\0" in text:
        raise ValueError("二进制文件只能预览或下载。")
    endings = re.findall(r"\r\n|\n|\r", text)
    return text.replace("\r\n", "\n").replace("\r", "\n"), bom, encoding, endings


def _view(relative, content, revision):
    text, bom, encoding, endings = _decode(content)
    eol = "混合" if len(set(endings)) > 1 else _EOL[endings[0]] if endings else "LF"
    return {
        "path": relative.as_posix(),
        "revision": revision,
        "text": text,
        "size": len(content),
        "encoding": encoding.upper() + (" BOM" if bom else ""),
        "eol": eol,
    }


def _create(root, relative, directory):
    if ordinary_project_directory(root, relative.parent) is None:
        raise ValueError("所选目录不是普通项目目录。")
    target = root / relative
    if target.exists() or target.is_symlink():
        raise WorkspaceConflict("此名称已存在，请换一个名称。")
    if git_project_root(root):
        check = git_at(
            root,
            "check-ignore",
            "--no-index",
            "--",
            relative.as_posix() + ("/" if directory else ""),
            timeout=5,
        )
        if check.returncode != 1:
            raise ValueError("此路径被 Git 忽略或无法核对，请选择项目中的普通路径。")
    if directory:
        target.mkdir()
        return {"path": relative.as_posix(), "kind": "directory"}
    with target.open("xb"):
        pass
    return _view(relative, b"", hashlib.sha256(b"").hexdigest())


def document(root: Path, data: dict, write: bool):
    relative = project_path(root, data.get("path"))
    if not write:
        if set(data) - {"path", "revision"}:
            raise ValueError("文件读取参数无效。")
        _, body, revision = _load(root, relative)
        if data.get("revision") == revision:
            return {"path": relative.as_posix(), "revision": revision, "unchanged": True}
        return _view(relative, body, revision)

    action = data.get("action")
    if action in ("create", "mkdir") and set(data) == {"action", "path"}:
        return _create(root, relative, action == "mkdir")
    if action != "save" or set(data) != {"action", "path", "text", "revision"}:
        raise ValueError("保存文件需要原始文件版本和完整内容。")
    text = data.get("text")
    if not isinstance(text, str) or "\0" in text:
        raise ValueError("只能保存普通文本。")
    path, old, current = _load(root, relative)
    if current != data["revision"]:
        raise WorkspaceConflict("文件已在磁盘上改变，未覆盖。请比较后再保存。")
    prior, bom, encoding, endings = _decode(old)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text == prior:
        return _view(relative, old, current)
    default = max(set(endings), key=endings.count) if endings else "\n"
    if len(set(endings)) > 1:
        rows = text.split("\n")
        body = (
            "".join(row + (endings[i] if i < len(endings) else default) for i, row in enumerate(rows[:-1]))
            + rows[-1]
        )
    else:
        body = text.replace("\n", default)
    try:
        updated = bom + body.encode(encoding)
    except UnicodeEncodeError:
        raise ValueError("文件包含无法编码的字符。") from None
    if len(updated) > LIMIT:
        raise ValueError("保存内容超过 4 MiB。")

    def check(temporary):
        mode = stat.S_IMODE(path.stat().st_mode)
        if not mode & stat.S_IWUSR:
            raise ValueError("文件为只读，未保存。")
        os.chmod(temporary, mode)
        if current != _load(root, relative)[2]:
            raise WorkspaceConflict("保存时磁盘内容发生变化，未覆盖。")

    write_atomic_bytes(path, updated, before_replace=check)
    return _view(relative, updated, hashlib.sha256(updated).hexdigest())
