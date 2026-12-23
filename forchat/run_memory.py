"""Freeze scoped Markdown references beside a run, outside its deliverable workspace."""
from __future__ import annotations

import hashlib
import json
import posixpath
import re
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from .atomic_file import read_regular_file, write_atomic_text
from .memory_store import MemoryStore, format_memory_index, project_scope, search_entries
from .workflow_package_files import workflow_package_file


_SNAPSHOT = ".forchat-run-memory.json"
_WORKFLOW_SCOPE = "workflow"
_MAX_ITEMS = 40
_MAX_DOC_BYTES = 24 * 1024
_MAX_SNAPSHOT_BYTES = 20 * 1024 * 1024
_PROJECT_BYTES = 12 * 1024 * 1024
_ID = re.compile(r"[a-f0-9]{32}\Z")
_LINK = re.compile(r"(?<!!)\]\((?P<target><[^>\r\n]+>|[^\s)]+)(?:[ \t]+\"[^\"\r\n]*\")?\)")
_PROJECT_GUIDES = ("AGENTS.md", "MEMORY.md", "docs/index.md", "docs/MEMORY.md")


def _read_file(path: Path, limit: int) -> str:
    data = read_regular_file(path, limit)
    if data is None:
        raise ValueError("运行参考文件必须是普通的小型文件。")
    return data.decode("utf-8-sig")


def _reference(document: PurePosixPath, target: str) -> PurePosixPath | None:
    try:
        url = urlsplit(target.removeprefix("<").removesuffix(">"))
    except ValueError:
        return None
    path = unquote(url.path)
    if url.scheme or url.netloc or url.query or not path or path.startswith("/") or "\\" in path:
        return None
    if any(ord(char) < 32 for char in path):
        return None
    relative = PurePosixPath(posixpath.normpath(str(document.parent / path)))
    return relative if relative.suffix.casefold() == ".md" and ".." not in relative.parts else None


def _workflow_notes(package: Path) -> list[dict]:
    pending = [PurePosixPath("MEMORY.md")]
    documents: dict[PurePosixPath, str] = {}
    seen: set[PurePosixPath] = set()
    while pending and len(seen) < _MAX_ITEMS:
        relative = pending.pop(0)
        if relative in seen:
            continue
        seen.add(relative)
        try:
            text = _read_file(workflow_package_file(package, Path(*relative.parts)), _MAX_DOC_BYTES)
        except (OSError, ValueError, RuntimeError):
            continue
        documents[relative] = text
        for match in _LINK.finditer(text):
            path = _reference(relative, match.group("target"))
            if path is not None and path not in seen and path not in pending:
                pending.append(path)
            if len(pending) + len(seen) >= _MAX_ITEMS:
                break

    ids = {path: hashlib.sha256(str(path).encode()).hexdigest()[:32] for path in documents}
    notes = []
    for path, text in documents.items():
        def rewrite(match: re.Match[str]) -> str:
            identity = ids.get(_reference(path, match.group("target")))
            return f"]({identity}.md)" if identity else match.group()

        notes.append({"id": ids[path], "title": str(path), "text": _LINK.sub(rewrite, text),
                      "createdAt": 0, "updatedAt": 0})
    return notes


def project_references(entries: list[dict]) -> list[dict]:
    """Reserve space for pinned entries before filling the searchable snapshot."""
    remaining = _PROJECT_BYTES
    included = set()
    for note in sorted(entries, key=lambda n: n.get("loading") != "startup"):
        size = len(json.dumps(note, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
        if size <= remaining:
            remaining -= size
            included.add(note["id"])
    return [note for note in entries if note["id"] in included]


def snapshot_run_memory(run_dir: Path, package: Path, project_memory: tuple[Path, str] | None) -> None:
    scopes = {}
    if project_memory is not None:
        profile, project_id = project_memory
        store = MemoryStore(profile)
        try:
            if store.enabled():
                scope = project_scope(project_id)
                entries = store.entries(scope)
                notes = project_references(entries)
                if notes:
                    scopes[scope] = {"label": "项目记忆", "notes": notes,
                                     "omitted": len(entries) - len(notes)}
        except (OSError, ValueError, RuntimeError):
            pass
    if docs := _workflow_notes(package):
        scopes[_WORKFLOW_SCOPE] = {"label": "工作流资料", "notes": docs}
    if scopes:
        content = json.dumps(scopes, ensure_ascii=False, separators=(",", ":"))
        if len(content.encode("utf-8")) <= _MAX_SNAPSHOT_BYTES:
            write_atomic_text(run_dir / _SNAPSHOT, content)


def project_guide_paths(workspace: Path) -> list[str]:
    guides = []
    for relative in _PROJECT_GUIDES:
        try:
            workflow_package_file(workspace, Path(relative))
        except (OSError, ValueError, RuntimeError):
            continue
        guides.append(relative)
    return guides


class FrozenRunMemory:
    """Read-only adapter for the same scoped memory tool used by live conversations."""

    def __init__(self, run_dir: Path):
        self.digest = ""
        try:
            document = _read_file(run_dir / _SNAPSHOT, _MAX_SNAPSHOT_BYTES)
            scopes = json.loads(document)
            self.digest = hashlib.sha256(document.encode("utf-8")).hexdigest()
        except (OSError, ValueError, RuntimeError):
            scopes = {}
        self.labels = {}
        self._notes = {}
        self.omitted = 0
        if isinstance(scopes, dict):
            for scope, item in scopes.items():
                if (not (scope.startswith("project:") or scope == _WORKFLOW_SCOPE)
                        or not isinstance(item, dict) or not isinstance(item.get("label"), str)
                        or not isinstance(item.get("notes"), list)):
                    continue
                notes = [note for note in item["notes"]
                         if isinstance(note, dict) and all(isinstance(note.get(key), str) for key in ("id", "title", "text"))
                         and _ID.fullmatch(note["id"])]
                if notes:
                    self.labels[scope] = item["label"]
                    self._notes[scope] = {note["id"]: note for note in notes}
                    if type(item.get("omitted")) is int:
                        self.omitted += item["omitted"]

    def enabled(self) -> bool:
        return bool(self.labels)

    def tools(self, *, expected_digest=None):
        from .tools.memory import bind_memory_store

        if expected_digest is not None and (not self.labels or self.digest != expected_digest):
            raise ValueError("运行资料快照丢失或已改变，无法按原版本读取。")
        tools = bind_memory_store(self, self.labels)
        if tools:
            tools["memory"][1].run_memory_sha256 = self.digest
        return tools

    def index(self, scope: str) -> str:
        return format_memory_index(self.list(scope))

    def entries(self, scope: str) -> list[dict]:
        return list(self._notes.get(scope, {}).values())

    def list(self, scope: str, *, query: str = "", offset: int = 0, limit: int | None = None) -> list[dict]:
        matches = search_entries(self.entries(scope), query)
        return matches[offset:offset + limit if limit is not None else None]

    def get(self, scope: str, identity: str) -> dict:
        try:
            return self._notes[scope][identity]
        except KeyError:
            raise LookupError("找不到这条冻结记忆。") from None
