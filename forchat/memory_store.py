"""Owner-managed Markdown memory, stored independently of conversations."""
from __future__ import annotations

import hashlib
import json
import math
import re
import stat
import time
from contextlib import contextmanager
from itertools import islice
from pathlib import Path
from typing import Iterable
from uuid import uuid4

from .atomic_file import read_regular_file, write_atomic_text
from .primitives.store import execution_lock


_PROJECT_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")
_MEMORY_ID = re.compile(r"[0-9a-f]{32}\Z")
_HEADER = "<!-- forchat-memory-v1 "
_CREDENTIAL = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[A-Za-z0-9_-]{12,}|"
    r"\b(?:bearer|authorization\s*[:=]\s*basic)\s+[A-Za-z0-9._~+/=-]{12,}|"
    r"(?:api[_ -]?key|access[_ -]?token|\btoken|password|secret|密码|授权码|验证码)"
    r"""["']?\s*(?:[:=：]|是)\s*['"]?[^\s'"]{4,}""",
    re.IGNORECASE,
)
MAX_TITLE = 120
MAX_TEXT = 8000
MAX_RECORD_BYTES = 32 * 1024 + 1024
MAX_RESULTS = 100


class MemoryConflict(RuntimeError):
    pass


class MemoryUnavailable(ValueError):
    pass


def project_scope(project_id: str) -> str:
    if not isinstance(project_id, str) or not _PROJECT_ID.fullmatch(project_id):
        raise ValueError("无效的记忆范围")
    return f"project:{project_id}"


def _plain_directory(path: Path, *, create: bool) -> Path:
    if create:
        path.mkdir(exist_ok=True)
    attributes = path.lstat()
    if (not stat.S_ISDIR(attributes.st_mode) or getattr(attributes, "st_reparse_tag", 0)
            or path.resolve(strict=True) != path):
        raise MemoryUnavailable("记忆目录不可用")
    return path


def _title(value: object) -> str:
    if not isinstance(value, str) or any(ord(char) < 32 and char not in "\t\r\n" for char in value):
        raise ValueError("记忆标题格式无效")
    title = " ".join(value.split())
    if not 1 <= len(title) <= MAX_TITLE:
        raise ValueError("请填写 120 字以内的记忆标题")
    return title


def _text(value: object) -> str:
    if (not isinstance(value, str) or "\x00" in value or not value.strip()
            or len(value) > MAX_TEXT):
        raise ValueError("请填写 8000 字以内的记忆内容")
    return value


def _record_text(entry: dict) -> str:
    meta = {key: entry[key] for key in ("id", "createdAt", "updatedAt", "loading")}
    header = json.dumps(meta, ensure_ascii=True, separators=(",", ":"))
    return f"{_HEADER}{header} -->\n# {entry['title']}\n\n{entry['text']}"


def contains_memory_credential(text: str) -> bool:
    return bool(_CREDENTIAL.search(text))


def _safe_content(title: str, text: str) -> None:
    if contains_memory_credential(f"{title}\n{text}"):
        raise ValueError("这条内容包含凭据，不能保存为记忆。")


def _loading(value: object) -> str:
    if value not in ("startup", "on_demand"):
        raise ValueError("请选择启动加载或按需读取。")
    return value


def _check_version(prior: dict | None, expected: float | None) -> None:
    if expected is None:
        return
    if not prior or type(expected) not in (int, float) or not math.isfinite(expected):
        raise ValueError("无效的知识条目版本")
    if prior["updatedAt"] != expected:
        raise MemoryConflict("该条目已在其他会话更新，已保留你的输入。请核对最新内容后再操作。")


def _decode(path: Path, payload: bytes) -> dict:
    header, first_break, body = payload.decode("utf-8-sig").partition("\n")
    newline = "\r\n" if header.endswith("\r") else "\n"
    header = header.removesuffix("\r")
    if not first_break or not header.startswith(_HEADER) or not header.endswith(" -->"):
        raise ValueError("无效的记忆文件")
    metadata = json.loads(header[len(_HEADER):-4])
    heading, heading_end, contents = body.partition(newline * 2)
    if (not isinstance(metadata, dict) or metadata.get("id") != path.stem or not heading_end or not heading.startswith("# ")
            or any(type(metadata.get(key)) not in (int, float) or not math.isfinite(metadata[key])
                   or not 0 <= metadata[key] <= 253402300799
                   for key in ("createdAt", "updatedAt"))):
        raise ValueError("无效的记忆文件")
    title, text = _title(heading[2:]), _text(contents)
    _safe_content(title, text)
    return {"id": path.stem, "title": title, "text": text,
            "loading": _loading(metadata.get("loading", "on_demand")),
            "createdAt": metadata["createdAt"], "updatedAt": metadata["updatedAt"]}


def search_entries(entries: Iterable[dict], query: str) -> list[dict]:
    if not isinstance(query, str) or len(query) > 200:
        raise ValueError("搜索词过长")
    needle = query.strip().casefold()
    return [entry for entry in entries if not needle or any(
        needle in entry[key].casefold() for key in ("title", "text"))]


def format_memory_index(entries: Iterable[dict]) -> str:
    lines = ["# 已保存的记忆"]
    for entry in islice(entries, 24):
        # Markdown links expose only titles and same-scope IDs to the model.
        title = re.sub(r"([\\`*_{}\[\]()<>#+!|])", r"\\\1", entry["title"])
        lines.append(f"- [{title}]({entry['id']}.md)")
    return "\n".join(lines) if len(lines) > 1 else ""


class MemoryStore:
    def __init__(self, profile: Path):
        self.profile = Path(profile).resolve()
        self.root = self.profile / "memory"

    def _root(self, *, create: bool = False) -> Path:
        if self.profile.resolve() != self.profile:
            raise MemoryUnavailable("记忆目录不可用")
        if create:
            self.profile.mkdir(parents=True, exist_ok=True)
        return _plain_directory(self.root, create=create)

    def _folder(self, scope: str, *, create: bool = False) -> Path:
        if not isinstance(scope, str):
            raise ValueError("无效的记忆范围")
        parts = ("personal",)
        if scope != "personal":
            key = project_scope(scope.removeprefix("project:"))
            # A case-insensitive filesystem must still keep distinct project IDs apart.
            parts = ("projects", hashlib.sha256(key.encode()).hexdigest())
        folder = self._root(create=create)
        for part in parts:
            folder = _plain_directory(folder / part, create=create)
        return folder

    @staticmethod
    def _file(folder: Path, id: str) -> Path:
        if not isinstance(id, str) or not _MEMORY_ID.fullmatch(id):
            raise ValueError("无效的记忆编号")
        return folder / f"{id}.md"

    @staticmethod
    def _read(path: Path) -> dict:
        try:
            raw = read_regular_file(path, MAX_RECORD_BYTES)
        except FileNotFoundError as exc:
            raise LookupError("找不到这条记忆") from exc
        if raw is None:
            raise MemoryUnavailable("记忆文件不可用")
        try:
            return _decode(path, raw)
        except (ValueError, OverflowError) as exc:
            raise MemoryUnavailable("无法读取记忆文件") from exc

    @contextmanager
    def _write_lock(self, folder: Path):
        try:
            lock = read_regular_file(folder / "execution.lock", 1)
            if lock is None:
                raise MemoryUnavailable("记忆文件锁不可用")
        except FileNotFoundError:
            pass
        try:
            with execution_lock(folder):
                yield
        except MemoryConflict:
            raise
        except RuntimeError as exc:
            raise MemoryConflict("记忆正在更新，请稍后重试") from exc

    def enabled(self) -> bool:
        try:
            raw = read_regular_file(self._root() / "settings.json", 4096)
        except FileNotFoundError:
            return True
        try:
            settings = json.loads(raw) if raw is not None else {}
            if isinstance(settings, dict) and type(settings.get("enabled")) is bool:
                return settings["enabled"]
        except ValueError:
            pass
        raise MemoryUnavailable("无法读取记忆设置")

    def set_enabled(self, enabled: bool) -> bool:
        if type(enabled) is not bool:
            raise ValueError("请选择是否启用记忆")
        folder = self._root(create=True)
        with self._write_lock(folder):
            write_atomic_text(folder / "settings.json", json.dumps({"enabled": enabled}))
        return enabled

    def get(self, scope: str, id: str) -> dict:
        try:
            return self._read(self._file(self._folder(scope), id))
        except FileNotFoundError as exc:
            raise LookupError("找不到这条记忆") from exc

    def list(self, scope: str, *, query: str = "", offset: int = 0, limit: int = MAX_RESULTS) -> list[dict]:
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= MAX_RESULTS + 1:
            raise ValueError("无效的记忆分页")
        return search_entries(self.entries(scope), query)[offset:offset + limit]

    def entries(self, scope: str) -> list[dict]:
        try:
            folder = self._folder(scope)
        except FileNotFoundError:
            return []
        entries = []
        for path in folder.glob("*.md"):
            if not _MEMORY_ID.fullmatch(path.stem):
                continue
            try:
                entry = self._read(path)
            except (OSError, LookupError, MemoryUnavailable):
                continue
            entries.append(entry)
        entries.sort(key=lambda item: (item["updatedAt"], item["id"]), reverse=True)
        return entries

    def index(self, scope: str) -> str:
        return format_memory_index(self.list(scope, limit=24))

    def save(self, scope: str, title: str, text: str, *, id: str | None = None,
             loading: str | None = None, expected_updated_at: float | None = None) -> dict:
        title, text = _title(title), _text(text)
        _safe_content(title, text)
        folder = self._folder(scope, create=True)
        new = id is None
        path = self._file(folder, uuid4().hex if new else id)
        with self._write_lock(folder):
            prior = None if new else self._read(path)
            _check_version(prior, expected_updated_at)
            # Consecutive saves can share one system clock tick. Serialize the
            # timestamp across the whole scope, including writes from other stores.
            newest = self.entries(scope)
            now = time.time()
            if newest:
                now = max(now, math.nextafter(newest[0]["updatedAt"], math.inf))
            mode = (prior or {}).get("loading", "on_demand") if loading is None else _loading(loading)
            entry = {"id": path.stem, "title": title, "text": text,
                     "loading": mode,
                     "createdAt": prior["createdAt"] if prior is not None else now, "updatedAt": now}
            write_atomic_text(path, _record_text(entry), newline="\n")
            return entry

    def forget(self, scope: str, id: str, *, expected_updated_at: float | None = None) -> bool:
        try:
            folder = self._folder(scope)
            path = self._file(folder, id)
            with self._write_lock(folder):
                _check_version(self._read(path), expected_updated_at)
                path.unlink()
            return True
        except (FileNotFoundError, LookupError):
            return False
