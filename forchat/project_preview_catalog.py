"""Git versions and evidence declared by a local project preview profile."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from urllib.parse import quote

from .preview_spec import HEALTH_PATH
from .project_input import git_project_root
from .project_tasks import _PROJECT_ID
from .project_versions import accepted_artifact, is_version_run, version_record
from .run_batch import RunBatch
from .worktree import git_at


COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class Artifact:
    name: str
    path: Path
    kind: str
    sha256: str | None


def _ordinary_directory(value: object) -> Path | None:
    if not isinstance(value, str) or not value:
        return None
    path = Path(value)
    if not path.is_absolute() or path == path.parent or path.resolve() != path or not path.is_dir():
        raise ValueError("项目预览目录必须是现有的本地普通目录")
    return path


def _artifact_path(root: Path, commit: str, name: str) -> Path | None:
    if "\\" in name or ":" in name or "\0" in name:
        return None
    path = Path(name)
    if path.is_absolute() or len(path.parts) < 2 or path.parts[0] != commit or ".." in path.parts:
        return None
    full = root / path
    return full if full.resolve() == full and full.is_file() else None


def _report(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    checks = []
    declared = value.get("checks")
    for item in declared[:100] if isinstance(declared, list) else ():
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        status = str(item.get("status", "info")).lower()
        checks.append({"name": item["name"][:200],
                       "status": status if status in ("pass", "fail", "skipped", "info") else "info",
                       "detail": str(item.get("detail") or "")[:2000]})
    return {"title": str(value.get("title") or "验收报告")[:200],
            "summary": str(value.get("summary") or "")[:20_000], "checks": checks}


class ProjectPreviewCatalog:
    def __init__(self, sessions, tasks):
        self.sessions = sessions
        self.tasks = tasks
        self.root = (sessions.root / "project-previews").resolve()
        self._refs = {}

    def profile(self, project_id: str, *, allow_snapshot_only: bool = False) -> tuple[Path | None, dict]:
        if not _PROJECT_ID.fullmatch(project_id):
            raise LookupError("项目不存在")
        if not any(item["id"] == project_id for item in self.sessions.list_projects()):
            for _, batch in RunBatch(self.tasks.manager).records():
                projects = batch.get("projects") if isinstance(batch, dict) else None
                if isinstance(projects, list) and any(isinstance(item, dict) and item.get("id") == project_id for item in projects):
                    return None, {}
            raise LookupError("项目不存在")
        path = self.root / f"{project_id}.json"
        if not path.is_file():
            return None, {}
        if path.resolve() != path or path.stat().st_size > 1_000_000:
            raise ValueError("项目预览配置无效")
        profile = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(profile, dict):
            raise ValueError("项目预览配置无效")
        binding = self.tasks.binding(project_id) or {}
        try:
            repo = _ordinary_directory(profile.get("repo") or binding.get("source"))
        except (OSError, RuntimeError, ValueError):
            if not allow_snapshot_only:
                raise
            repo = None
        if allow_snapshot_only and git_project_root(repo) is None:
            repo = None
        return repo, profile

    def git_refs(self, repo: Path) -> list[dict]:
        now = monotonic()
        if (cached := self._refs.get(repo)) and now - cached[0] < 3:
            return cached[1]
        refs = git_at(repo, "for-each-ref", "--count=100", "--sort=-committerdate",
                      "--format=%(objectname)%09%(refname:short)%09%(committerdate:unix)%09%(subject)",
                      "refs/heads", timeout=5)
        if refs.returncode:
            raise ValueError("项目预览目录不是可读取的 Git 仓库")
        rows = []
        for line in refs.stdout.splitlines():
            pieces = line.split("\t", 3)
            if len(pieces) == 4 and COMMIT.fullmatch(pieces[0]):
                commit, branch, timestamp, subject = pieces
                rows.append({"commit": commit, "branch": branch, "committedAt": int(timestamp) if timestamp.isdigit() else None,
                             "summary": subject})
        self._refs[repo] = (now, rows)
        return rows

    @staticmethod
    def registered(profile: dict) -> dict[str, dict]:
        value = profile.get("versions", [])
        if not isinstance(value, list):
            raise ValueError("项目版本配置无效")
        return {row["commit"]: row for row in value[:100] if isinstance(row, dict)
                and isinstance(row.get("commit"), str) and COMMIT.fullmatch(row["commit"])}

    @staticmethod
    def launch(profile: dict) -> tuple[list[str], str]:
        value = profile.get("launch")
        if not isinstance(value, dict):
            raise ValueError("此项目尚未配置启动命令")
        argv, health = value.get("argv"), value.get("health", "/")
        if (not isinstance(argv, list) or not 1 <= len(argv) <= 32 or
                not all(isinstance(item, str) and 0 < len(item) <= 2000 and "\0" not in item for item in argv)
                or not isinstance(health, str) or not HEALTH_PATH.fullmatch(health)):
            raise ValueError("项目的启动命令或健康检查地址无效")
        return argv, health

    def artifact(self, profile: dict, commit: str, index: int) -> Artifact | None:
        root = _ordinary_directory(profile.get("evidenceRoot"))
        row = self.registered(profile).get(commit) or {}
        items = row.get("artifacts", [])
        if root is None or not isinstance(items, list) or not 0 <= index < min(100, len(items)):
            return None
        item = items[index]
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            return None
        path = _artifact_path(root, commit, item["path"])
        if path is None:
            return None
        digest, kind = item.get("sha256"), item.get("type")
        if digest is not None and (not isinstance(digest, str) or not SHA256.fullmatch(digest)):
            raise ValueError("产物摘要无效")
        return Artifact(str(item.get("name") or path.name)[:200], path,
                        kind if kind in ("image", "text", "archive", "report") else "text", digest)

    def artifact_for_version(self, project_id: str, identity: str, index: int) -> Artifact | None:
        accepted = is_version_run(identity)
        _, profile = self.profile(project_id, allow_snapshot_only=accepted)
        if accepted:
            row = version_record({"versions": self.tasks.versions(project_id)}, identity)
            if found := accepted_artifact(self.tasks._directory(project_id), row, index):
                item, path = found
                return Artifact(item["name"], path, item["type"], item["sha256"])
            return None
        return self.artifact(profile, identity, index)

    def version(self, project_id: str, profile: dict, row: dict, git: dict | None) -> dict:
        commit = row["commit"]
        artifacts = []
        artifact_rows = row.get("artifacts") or []
        for index in range(min(len(artifact_rows), 100)) if isinstance(artifact_rows, list) else ():
            if item := self.artifact(profile, commit, index):
                url = f"/projects/{quote(project_id, safe='')}/versions/{commit}/artifacts/{index}"
                path = Path(artifact_rows[index]["path"]).relative_to(commit).as_posix()
                artifacts.append({"name": item.name, "path": path, "type": item.kind, "url": url})
        report = _report(row.get("report"))
        if report is not None:
            if original := next((item["url"] for item in artifacts if item["type"] == "report"), None):
                report["url"] = original
        role = row.get("role")
        branch = str(row.get("branch") or (git or {}).get("branch") or "")[:200]
        return {"commit": commit, "branch": branch, "title": str(row.get("title") or branch)[:200],
                "committedAt": (git or {}).get("committedAt"),
                "role": role if role in ("delivered", "candidate") else "branch",
                "summary": str(row.get("summary") or (git or {}).get("summary") or "")[:2000],
                "runId": row["runId"] if isinstance(row.get("runId"), str) else None,
                "report": report, "artifacts": artifacts}

    @staticmethod
    def preview_path(row: dict) -> str:
        value = row.get("previewPath")
        if (isinstance(value, str) and len(value) <= 1000 and value.startswith("/") and not value.startswith("//")
                and "\\" not in value and all(ord(char) > 32 and ord(char) != 127 for char in value)):
            return value
        return "/"
