"""The local Markdown library. Its files are the notes, not an export cache."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
from contextvars import ContextVar
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from .app_paths import app_data_dir
from .atomic_file import read_regular_file as _read_regular_file
from .atomic_file import write_atomic_bytes, write_atomic_text
from .note_images import (
    NOTE_IMAGE_MAX_BYTES,
    image_digest,
    image_info,
    image_path,
    parse_note_image,
)
from .session_attachments import verify_image

LIBRARY_DIR = "ForChat Notes"
COLLECTIONS = {"journal": "日记", "prompt": "提示词", "clip": "摘录"}
NOTE_ID = re.compile(r"[a-f0-9]{32}\Z")
NOTE_FILE = re.compile(r"\d{8}T\d{12}Z-(?P<id>[a-f0-9]{32})\.md\Z")
MAX_TEXT_BYTES = 92_000
MAX_NOTE_BYTES = MAX_TEXT_BYTES * 2
MAX_COMMENT_BYTES = 24_000
DEFAULT_LIMIT = 40
MAX_LIMIT = 80
_HEADER = "<!-- forchat-note-v1 "
pet_notes_state: ContextVar[Path | None] = ContextVar("pet_notes_state", default=None)


class LibraryUnavailable(ValueError):
    pass


class NoteChanged(ValueError):
    pass


def note_config_path(profile: Path | None = None) -> Path:
    env = os.environ.get("FORCHAT_NOTES_CONFIG")
    return Path(env) if env else (profile or app_data_dir()) / ".notes" / "library.json"


def _plain_label(value: object, field: str, limit: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ValueError(f"{field}必须是{limit}字以内的文本")
    _utf8_size(value, field)
    return " ".join(value.split()) or None


def _utf8_size(value: str, field: str) -> int:
    try:
        return len(value.encode("utf-8"))
    except UnicodeError as exc:
        raise ValueError(f"{field}包含无效字符") from exc


def _original_text(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("请输入要保存的正文")
    if _utf8_size(value, "正文") > MAX_TEXT_BYTES:
        raise ValueError("正文超过笔记大小上限")
    return value


def _source_url(value: object) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > 4096 or re.search(r"[\s<>\\\x00-\x1f]", value):
        raise ValueError("来源必须是有效的网页地址")
    _utf8_size(value, "来源地址")
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError as exc:
        raise ValueError("来源必须是有效的网页地址") from exc
    if url.scheme not in ("http", "https") or not host or port == 0 or url.username or url.password:
        raise ValueError("来源必须是有效的网页地址")
    return value


def _capture_time(value: object) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("无效的采集时间")
    try:
        captured = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("无效的采集时间") from exc
    if captured.tzinfo is None:
        raise ValueError("采集时间需要包含时区")
    if not 1970 <= captured.year <= 9998:
        raise ValueError("无效的采集时间")
    try:
        return captured.astimezone(timezone.utc)
    except (OverflowError, ValueError) as exc:
        raise ValueError("无效的采集时间") from exc


def _directory(path: Path, *, create: bool = False) -> Path:
    if create:
        path.mkdir(exist_ok=True)
    properties = path.lstat()
    if (not stat.S_ISDIR(properties.st_mode) or getattr(properties, "st_reparse_tag", 0)
            or path.resolve(strict=True) != path):
        raise LibraryUnavailable("笔记文件夹不可用")
    return path


def _decode_note(path: Path, kind: str, raw: str) -> dict | None:
    first, _, rest = raw.removeprefix("\ufeff").partition("\n")
    newline = "\r\n" if first.endswith("\r") else "\n"
    first = first.removesuffix("\r")
    if not first.startswith(_HEADER) or not first.endswith(" -->"):
        return None
    metadata = json.loads(first[len(_HEADER):-4])
    identity = NOTE_FILE.fullmatch(path.name).group("id")
    if not isinstance(metadata, dict) or metadata.get("id") != identity or metadata.get("kind") != kind:
        return None
    properties = ("id", "kind", "title", "createdAt", "date", "sourceUrl", "sourceTitle")
    if any(not isinstance(metadata.get(name), str) for name in properties[:5]):
        return None
    for name in properties[5:]:
        if metadata.get(name) is not None and not isinstance(metadata[name], str):
            return None
    _source_url(metadata.get("sourceUrl"))
    _, heading_end, contents = rest.partition(newline * 2)
    if not heading_end:
        return None
    original, note_comment = contents, None
    if metadata.get("hasComment") is True:
        original, marker, note_comment = contents.rpartition(_comment_marker(identity).replace("\n", newline))
        if not marker:
            return None
        note_comment = note_comment.removesuffix(newline)
    result = {**{name: metadata.get(name) for name in properties}, "text": original.removesuffix(newline),
              "path": str(path), "comment": note_comment}
    if (image := metadata.get("image")) is not None:
        if kind != "clip" or not isinstance(image, dict):
            return None
        result["image"] = image_info(identity, image.get("mediaType"), image.get("sha256"))
    return result


def _read_note(path: Path, kind: str) -> dict | None:
    try:
        raw = _read_regular_file(path, MAX_NOTE_BYTES)
        return _decode_note(path, kind, raw.decode("utf-8")) if raw is not None else None
    except (OSError, ValueError):
        return None


def _comment_marker(identity: str) -> str:
    return f"\n<!-- forchat-comment:{identity} -->\n\n## AI 简评\n\n"


def _markdown_label(value: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()<>#+!|])", r"\\\1", value)


def _encode_note(note: dict) -> str:
    metadata = {name: value for name, value in note.items() if name not in {"text", "path", "comment"}}
    metadata["hasComment"] = note["comment"] is not None
    figure = ""
    if image := note.get("image"):
        metadata["image"] = {key: image[key] for key in ("mediaType", "sha256")}
        filename = image_path(Path(note["path"]), note["id"], image["mediaType"]).name
        figure = f"\n![图片摘录]({filename})"
    # Keep the metadata inside one HTML comment even if the title is user-provided markup.
    header = json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).replace("--", "\\u002d\\u002d")
    title = _markdown_label(note["title"])
    source_title = _markdown_label(note["sourceTitle"] or "")
    source_link = f"<{note['sourceUrl']}>" if note["sourceUrl"] else ""
    source = "\n来源：" + " · ".join(filter(None, (source_title, source_link))) if source_title or source_link else ""
    contents = f"{_HEADER}{header} -->\n# {title}\n记录于 {note['createdAt']}{source}{figure}\n\n{note['text']}\n"
    if note["comment"] is not None:
        contents += f"{_comment_marker(note['id'])}{note['comment']}\n"
    return contents


def _publish_image(note: dict, media_type: str, content: bytes) -> Path | None:
    asset = image_path(Path(note["path"]), note["id"], media_type)
    try:
        existing = _read_regular_file(asset, NOTE_IMAGE_MAX_BYTES)
    except FileNotFoundError:
        write_atomic_bytes(asset, content)
        return asset
    if existing != content:
        raise NoteChanged("目标图片文件已存在且内容不一致")
    return None


def _publish_note(path: Path, note: dict, image: tuple[str, bytes] | None) -> None:
    asset_created = _publish_image(note, *image) if image is not None else None
    try:
        write_atomic_text(path, _encode_note(note), newline="\n")
    except Exception:
        if asset_created is not None:
            try:
                asset_created.unlink(missing_ok=True)
            except OSError:
                pass
        raise


class NoteLibrary:
    def __init__(self, state_path: Path | None = None):
        self.state_path = state_path or note_config_path()
        self._lock = threading.RLock()

    def set_root(self, value: object) -> dict:
        if not isinstance(value, str) or not value.strip() or "\x00" in value or len(value) > 4096:
            raise ValueError("请选择有效的本机文件夹")
        requested = Path(value)
        if not requested.is_absolute() or requested.drive.startswith("\\"):
            raise ValueError("请选择本机文件夹的绝对路径")
        try:
            root = _directory(requested.resolve(strict=True))
        except (OSError, RuntimeError) as exc:
            raise ValueError("笔记文件夹不存在或不可用") from exc
        with self._lock:
            self._collections(root, create=True)
            write_atomic_text(self.state_path, json.dumps({"path": str(root)}, ensure_ascii=False))
            return self.list()

    def _root(self) -> Path | None:
        try:
            record = json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise LibraryUnavailable("无法读取笔记文件夹设置") from exc
        value = record.get("path") if isinstance(record, dict) else None
        if not isinstance(value, str) or not value or not Path(value).is_absolute():
            raise LibraryUnavailable("笔记文件夹设置无效")
        return _directory(Path(value))

    @staticmethod
    def _collections(root: Path, *, create: bool = False) -> dict[str, Path]:
        try:
            library = _directory(root / LIBRARY_DIR, create=create)
        except FileNotFoundError:
            return {}
        result = {}
        for kind, folder in COLLECTIONS.items():
            try:
                result[kind] = _directory(library / folder, create=create)
            except FileNotFoundError:
                continue
        return result

    def list(self, *, limit: int = DEFAULT_LIMIT, offset: int = 0, kind: str | None = None, query: str = "") -> dict:
        if kind is not None and kind not in COLLECTIONS:
            raise ValueError("无效的笔记分类")
        if len(query) > 240:
            raise ValueError("搜索词过长")
        query = query.strip().casefold()
        with self._lock:
            root = self._root()
            collections = self._collections(root) if root else {}
            paths = sorted(((file.name, category, file) for category, directory in collections.items()
                            if kind is None or category == kind
                            for file in directory.iterdir() if NOTE_FILE.fullmatch(file.name)), reverse=True)
            notes = (note for _, category, path in paths if (note := _read_note(path, category)) is not None)
            if query:
                fields = ("title", "text", "sourceTitle", "sourceUrl")
                notes = (note for note in notes if any(query in (note[field] or "").casefold() for field in fields))
            page = list(islice(notes, offset, offset + limit + 1))
            return {"root": str(root) if root else None, "items": page[:limit], "hasMore": len(page) > limit}

    @staticmethod
    def _find(collections: dict[str, Path], identity: str) -> dict | None:
        for kind, directory in collections.items():
            for path in directory.glob(f"*-{identity}.md"):
                if NOTE_FILE.fullmatch(path.name) and (note := _read_note(path, kind)) is not None:
                    return note
        return None

    def create(self, payload: dict, *, browser: bool = False) -> tuple[dict, bool]:
        kind = "clip" if browser else payload.get("kind")
        if not isinstance(kind, str) or kind not in COLLECTIONS:
            raise ValueError("请选择日记、提示词或摘录")
        image = parse_note_image(payload.get("image")) if browser else None
        text = payload.get("text")
        body = "" if image is not None and (text is None or text == "") else _original_text(text)
        source = _plain_label(payload.get("sourceTitle"), "来源标题", 240)
        url = _source_url(payload.get("sourceUrl"))
        title = (_plain_label(payload.get("title"), "标题", 240) or source or " ".join(body[:80].split())
                 or ("图片摘录" if image is not None else COLLECTIONS[kind]))
        captured = _capture_time(payload.get("capturedAt") if browser else None)
        key = payload.get("dedupeKey") if browser else None
        if key is not None and (not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key)):
            raise ValueError("无效的采集编号")
        dedupe = [key, url, body]
        digest = image_digest(image[1]) if image is not None else None
        if digest:
            dedupe.append(digest)
        identity = hashlib.sha256(json.dumps(dedupe, ensure_ascii=False).encode("utf-8")).hexdigest()[:32] if key else uuid4().hex
        with self._lock:
            root = self._root()
            if root is None:
                raise LibraryUnavailable("请先在 ForChat 的笔记库选择保存文件夹")
            collections = self._collections(root, create=True)
            if key and (existing := self._find({kind: collections[kind]}, identity)) is not None:
                if image is not None:
                    if existing.get("image") != image_info(identity, image[0], digest):
                        raise NoteChanged("已存摘录的图片信息有变更")
                    _publish_image(existing, *image)
                return existing, True
            stamp = captured.strftime("%Y%m%dT%H%M%S%fZ")
            path = collections[kind] / f"{stamp}-{identity}.md"
            if path.exists() or path.is_symlink():
                raise NoteChanged("目标笔记文件已存在")
            note = {"id": identity, "kind": kind, "title": title, "text": body, "sourceUrl": url,
                    "sourceTitle": source, "createdAt": captured.isoformat(timespec="milliseconds"),
                    "date": captured.astimezone().date().isoformat(), "path": str(path), "comment": None}
            if image is not None:
                note["image"] = image_info(identity, image[0], digest)
            _publish_note(path, note, image)
            return note, False

    def get(self, identity: str) -> dict:
        if not NOTE_ID.fullmatch(identity):
            raise LookupError("未找到这条笔记")
        with self._lock:
            root = self._root()
            note = self._find(self._collections(root), identity) if root else None
            if note is None:
                raise LookupError("未找到这条笔记")
            return note

    def image(self, identity: str, *, expected: dict | None = None) -> tuple[str, bytes]:
        with self._lock:
            note = self.get(identity)
            if expected is not None and note != expected:
                raise NoteChanged("笔记已变更，请重新读取图片")
            image = note.get("image")
            if image is None:
                raise LookupError("这条笔记没有图片")
            path = image_path(Path(note["path"]), identity, image["mediaType"])
            try:
                content = _read_regular_file(path, NOTE_IMAGE_MAX_BYTES)
            except FileNotFoundError as exc:
                raise LookupError("图片摘录的本机文件不存在") from exc
            if content is None or image_digest(content) != image["sha256"]:
                raise NoteChanged("图片摘录的本机文件已变更")
            verify_image(content, image["mediaType"])
            return image["mediaType"], content

    def save_comment(self, expected: dict, comment: str) -> dict:
        if not comment.strip() or _utf8_size(comment, "简评") > MAX_COMMENT_BYTES or "\x00" in comment:
            raise ValueError("简评内容无效")
        with self._lock:
            try:
                current = self.get(expected["id"])
            except LookupError as exc:
                raise NoteChanged("笔记文件已变更，请重新生成简评") from exc
            if current != expected:
                if all(current[field] == expected[field] for field in expected if field != "comment") and current["comment"]:
                    return current
                raise NoteChanged("笔记文件已变更，请重新生成简评")
            updated = {**current, "comment": comment}
            write_atomic_text(Path(current["path"]), _encode_note(updated), newline="\n")
            return updated


def recent_notes(limit: int = 10, *, state_path: Path | None = None) -> list[dict]:
    """Return notes from the selected library for an explicit local Pet inbox query."""
    library = NoteLibrary(state_path)
    notes = library.list(limit=max(1, min(20, int(limit))))["items"]
    return [{key: value for key, value in note.items() if key != "path"} for note in notes]
