"""Bounded package primitives shared by the Office preview codecs."""
from __future__ import annotations

import io
import posixpath
import struct
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

MAX_OFFICE_INPUT = 24 * 1024 * 1024
_PART_BYTES = 8 * 1024 * 1024
_TOTAL_READ_BYTES = 32 * 1024 * 1024
_CENTRAL_BYTES = 1024 * 1024
_ENTRIES = 5000


class OfficePreviewError(ValueError):
    """An Office artifact is unreadable or exceeds preview limits."""


def _check_directory(data: bytes) -> None:
    if len(data) > MAX_OFFICE_INPUT:
        raise OfficePreviewError("Office 文件超过 24 MB 预览上限")
    marker = data.rfind(b"PK\x05\x06", max(0, len(data) - 65557))
    if marker < 0 or len(data) - marker < 22:
        raise OfficePreviewError("Office 文件缺少有效的文档目录")
    if marker >= 20 and data[marker - 20:marker - 16] == b"PK\x06\x07":
        raise OfficePreviewError("Office 文件的文档目录超过预览上限")
    _, _, _, count, size = struct.unpack_from("<4H I", data, marker + 4)
    if count > _ENTRIES or size > _CENTRAL_BYTES:
        raise OfficePreviewError("Office 文件的文档目录超过预览上限")


class OfficePackage:
    def __init__(self, data: bytes):
        _check_directory(data)
        self._zip = zipfile.ZipFile(io.BytesIO(data))
        members = self._zip.infolist()
        if len(members) > _ENTRIES or len({part.filename for part in members}) != len(members):
            self._zip.close()
            raise OfficePreviewError("Office 文件的文档目录无效")
        self._remaining = _TOTAL_READ_BYTES

    def __enter__(self) -> OfficePackage:
        return self

    def __exit__(self, *_: object) -> None:
        self._zip.close()

    def read(self, part: str, *, max_bytes: int = _PART_BYTES) -> bytes | None:
        try:
            info = self._zip.getinfo(part)
        except KeyError:
            return None
        limit = min(max_bytes, self._remaining)
        if (
            info.file_size > limit
            or info.flag_bits & 1
            or info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
        ):
            raise OfficePreviewError("Office 文件的内部资源超过预览上限或已加密")
        with self._zip.open(info) as source:
            contents = source.read(limit + 1)
        if len(contents) > limit:
            raise OfficePreviewError("Office 文件的内部资源超过预览上限")
        self._remaining -= len(contents)
        return contents

    def xml(self, part: str) -> ET.Element | None:
        contents = self.read(part)
        if contents is None:
            return None
        # Strip NUL bytes so UTF-16/UTF-32 declarations receive the same check.
        declarations = contents.replace(b"\x00", b"").upper()
        if b"<!DOCTYPE" in declarations or b"<!ENTITY" in declarations:
            raise OfficePreviewError("Office 文件含有不支持的 XML 声明")
        return ET.fromstring(contents)

    def relationships(self, part: str) -> dict[str, str]:
        parent, basename = posixpath.split(part)
        root = self.xml(posixpath.join(parent, "_rels", basename + ".rels"))
        result = {}
        for relation in children(root, "Relationship"):
            if relation.get("TargetMode", "").lower() == "external":
                continue
            relationship_id = relation.get("Id")
            if relationship_id and (target := _package_target(parent, relation.get("Target", ""))):
                result[relationship_id] = target
        return result


def _package_target(parent: str, value: str) -> str | None:
    uri = urlsplit(value)
    if uri.scheme or uri.netloc or uri.query or uri.fragment:
        return None
    path = unquote(uri.path)
    if not path or "\\" in path or "\x00" in path:
        return None
    part = posixpath.normpath(path.lstrip("/") if path.startswith("/") else posixpath.join(parent, path))
    return part if part not in {".", ".."} and not part.startswith("../") else None


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def children(parent: ET.Element | None, name: str):
    return (
        node for node in (() if parent is None else parent)
        if local_name(node.tag) == name
    )


def child(parent: ET.Element | None, name: str) -> ET.Element | None:
    return next(children(parent, name), None)


def attr(node: ET.Element | None, name: str, default: str = "") -> str:
    if node is None:
        return default
    return next((value for key, value in node.attrib.items() if local_name(key) == name), default)


def positive_int(value: str, default: int = 0) -> int:
    if not value or len(value) > 9 or not value.isascii() or not value.isdecimal():
        return default
    return int(value)


@dataclass
class PreviewText:
    remaining: int = 1_000_000
    truncated: bool = False

    def take(self, value: str, max_chars: int = 8192) -> str:
        size = min(len(value), max_chars, self.remaining)
        self.remaining -= size
        if size < len(value):
            self.truncated = True
        return value[:size]
