"""Owner-only access to a project's bound directory and tracked files."""
from __future__ import annotations

from pathlib import Path
from subprocess import SubprocessError
from urllib.parse import parse_qs, urlsplit

from .project_input import (
    git_entries,
    git_project_root,
    is_tracked_file,
    ordinary_project_directory,
    ordinary_project_file,
    relative_project_file,
)
from .run_download import download_file
from .trigger_rule_http import local_trigger_client
from .worktree import git_at

_TEXT = set("c cc cpp cs css csv diff go h hpp htm html ini java js jsx mjs cjs json jsonl kt log lua md markdown mdown "
            "php ps1 py pyi rb rs sh sql svg toml ts tsv tsx txt xml yaml yml".split())
_CODE_NAMES = {"dockerfile", "makefile", "justfile", ".gitignore", ".editorconfig", ".gitattributes"}
_IMAGES = {"avif": "image/avif", "gif": "image/gif", "jpeg": "image/jpeg", "jpg": "image/jpeg",
           "png": "image/png", "webp": "image/webp", "bmp": "image/bmp", "ico": "image/x-icon"}
_BINARY = {"docx", "xlsx", "pdf"}
_MIB = 1024 * 1024


def _file_type(path: Path) -> tuple[str, bool, int] | None:
    suffix = path.suffix.lower().removeprefix(".")
    if suffix in _TEXT or path.name.lower() in _CODE_NAMES:
        # Even HTML and SVG sources are delivered as text, never executable in this origin.
        return "text/plain; charset=utf-8", True, 4 * _MIB
    if suffix in _IMAGES:
        return _IMAGES[suffix], True, 16 * _MIB
    if suffix in _BINARY:
        return "application/octet-stream", False, (64 if suffix == "pdf" else 24) * _MIB
    return None


def _repository_listing(root, relative):
    directory = ordinary_project_directory(root, relative)
    if directory is None:
        raise ValueError("目录不可用")
    listed = git_entries(root, relative)
    if relative.parts and listed is not None and relative not in listed:
        raise ValueError("目录未收录")
    rows = []
    for entry in directory.iterdir():
        child = relative / entry.name
        if relative_project_file(root, child.as_posix()) is None or (listed is not None and child not in listed):
            continue
        try:
            if entry.is_dir():
                if not ordinary_project_directory(root, child):
                    continue
                kind = "directory"
            elif ordinary_project_file(root, child):
                kind = "file"
            else:
                continue
            info = entry.stat()
            rows.append({"name": entry.name, "kind": kind, "modified": info.st_mtime,
                         "size": info.st_size if kind == "file" else None})
        except (OSError, RuntimeError):
            continue
    rows.sort(key=lambda row: (row["kind"] != "directory", row["name"].casefold(), row["name"]))
    readmes = {r["name"].casefold(): r["name"] for r in rows if r["kind"] == "file"}
    readme = next((readmes[n] for n in ("readme.md", "readme.markdown", "readme.txt", "readme") if n in readmes), None)
    head = None
    if git_project_root(root):
        result = git_at(root, "log", "-1", "--format=%h%x00%D%x00%s", timeout=5)
        if result.returncode == 0:
            pieces = result.stdout.rstrip("\r\n").split("\0", 2)
            if len(pieces) == 3:
                sha, refs, subject = pieces
                branch = next((ref[8:] for ref in refs.split(", ") if ref.startswith("HEAD -> ")), None)
                head = {"sha": sha, "branch": branch, "subject": subject}
    return {"entries": rows, "readme": readme, "head": head}


def project_directory(tasks, project_id, *, active_only=False):
    if tasks is None or not any(p["id"] == project_id and (not active_only or not p.get("archived"))
                                for p in tasks.sessions.list_projects()):
        raise LookupError("项目不存在或已归档。")
    return tasks.source_path((tasks.binding(project_id) or {}).get("source"))


def visible_project_file(root, relative):
    listed = git_entries(root, relative)
    if listed is None or relative in listed:
        return ordinary_project_file(root, relative)
    return None


def project_source_get(handler, path: str, tasks) -> bool:
    parts = path.strip("/").split("/")
    snapshot = len(parts) == 5 and parts[2] == "versions" and parts[4] == "source-file"
    if not snapshot and (len(parts) != 3 or parts[2] not in ("source", "source-file", "repository", "repository-file")):
        return False
    if parts[0] != "projects":
        return False
    if not local_trigger_client(handler, action="打开项目文件"):
        return True
    project_id = parts[1]
    try:
        if snapshot:
            directory = tasks.accepted_version(project_id, parts[3])[0] if tasks else None
        else:
            directory = project_directory(tasks, project_id)
    except (LookupError, OSError, RuntimeError, ValueError):
        directory = None
    if parts[2] == "source":
        if directory is None:
            handler._json(404, {"error": "找不到此项目的工作目录。"})
        else:
            handler._json(200, {"source": str(directory)})
        return True
    return serve_source(handler, directory, "repository-file" if snapshot else parts[2])


def serve_source(handler, directory, operation) -> bool:
    resolve = None
    file_type = None
    try:
        paths = parse_qs(urlsplit(handler.path).query, keep_blank_values=True, errors="strict", max_num_fields=8).get("path", [])
        if operation == "repository" and directory is not None and len(paths) <= 1:
            raw = paths[0] if paths else ""
            folder = relative_project_file(directory, raw) if raw else Path(".")
            if folder is not None:
                handler._json(200, _repository_listing(directory, folder))
                return True
        elif len(paths) == 1 and directory is not None:
            browse = operation == "repository-file"
            root = directory if browse else git_project_root(directory)
            relative = relative_project_file(root, paths[0]) if root is not None else None
            if relative is not None:
                file_type = _file_type(relative)
                if browse:
                    allowed = visible_project_file(root,relative)
                    file_type = file_type or ("application/octet-stream", False, 64 * _MIB)
                else:
                    allowed = file_type and is_tracked_file(root, relative) and ordinary_project_file(root,relative)
                if allowed:
                    def resolve():
                        return ordinary_project_file(root, relative)
    except (OSError, RuntimeError, ValueError, SubprocessError):
        pass
    if resolve is None:
        handler._json(404, {"error": "找不到此项目中的目录或文件。"})
    else:
        media_type, inline, maximum = file_type
        download_file(handler, resolve, media_type=media_type, inline=inline, max_bytes=maximum, private=True)
    return True
