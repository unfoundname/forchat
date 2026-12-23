"""Managed, independent previews of pinned Git commits."""
from __future__ import annotations

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock

from .input_snapshot import freeze_input_tree
from .preview_process import Preview, preview_port
from .project_preview_catalog import COMMIT, ProjectPreviewCatalog
from .project_static_preview import StaticPreview, static_entry
from .project_versions import accepted_version_view, frozen_version_source, is_version_run
from .service_processes import Source
from .worktree import GitWorktree


class ProjectPreviews:
    def __init__(self, sessions, tasks):
        self.catalog = ProjectPreviewCatalog(sessions, tasks)
        self._active: dict[tuple[str, str], Preview | StaticPreview] = {}
        self._lock = RLock()
        self._closed = False

    def inventory(self, project_id: str) -> dict:
        accepted = self.catalog.tasks.versions(project_id)
        repo, profile = self.catalog.profile(project_id, allow_snapshot_only=bool(accepted))
        if repo is None and not accepted:
            return {"configured": False, "versions": []}
        registered = self.catalog.registered(profile)
        refs: dict[str, dict] = {}
        if repo is not None:
            try:
                for row in self.catalog.git_refs(repo):
                    refs.setdefault(row["commit"], row)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                if not accepted:
                    raise
                repo = None
        versions = []
        with self._lock:
            for row in reversed(accepted):
                version = accepted_version_view(project_id, row)
                snapshot = frozen_version_source(self.catalog.tasks._directory(project_id), row["run_id"])
                available = snapshot and (profile.get("launch") or static_entry(snapshot))
                self._preview_state(project_id, version, bool(available))
                versions.append(version)
            for commit in dict.fromkeys([*registered, *refs]):
                row = registered.get(commit) or refs[commit]
                version = self.catalog.version(project_id, profile, row, refs.get(commit))
                self._preview_state(project_id, version, bool(repo and commit in registered and profile.get("launch")),
                                    self.catalog.preview_path(row))
                versions.append(version)
        return {"configured": True, "versions": versions}

    def _preview_state(self, project_id, version, can_preview, preview_path="/") -> None:
        launched = self._active.get((project_id, version["commit"]))
        version["preview"] = launched.describe() if launched else {
            "status": "stopped", "url": None, "error": None, "log": "",
        }
        if version["preview"]["url"] is not None:
            version["preview"]["url"] = version["preview"]["url"].rstrip("/") + preview_path
        version["canPreview"] = can_preview

    def change(self, project_id: str, commit: str, action: str) -> dict:
        if (not isinstance(commit, str) or not (COMMIT.fullmatch(commit) or is_version_run(commit))
                or action not in ("start", "stop")):
            raise ValueError("请选择一个已登记的项目版本和预览操作")
        repo, profile = self.catalog.profile(project_id, allow_snapshot_only=is_version_run(commit))
        key = (project_id, commit)
        with self._lock:
            if self._closed:
                raise RuntimeError("项目预览服务正在关闭")
            current = self._active.get(key)
            if action == "stop":
                if current is not None:
                    current.close()
            elif current is None or current.disposed or current.describe()["status"] in ("failed", "stopped"):
                snapshot = None
                if is_version_run(commit):
                    snapshot = self.catalog.tasks.accepted_version(project_id, commit)
                elif repo is None or commit not in self.catalog.registered(profile):
                    raise ValueError("这个版本尚未配置为可启动的项目预览")
                if snapshot and not profile.get("launch") and static_entry(snapshot[0]):
                    self._active[key] = StaticPreview(*snapshot)
                else:
                    self._active[key] = self._start(repo, profile, project_id, commit, snapshot)
                if workspace := getattr(getattr(self.catalog.tasks, "manager", None), "project_workspace", None):
                    workspace.services.wake()
        return self.inventory(project_id)

    def services(self):
        """Check startup and process exit even if no one is looking at the versions page."""
        with self._lock:
            result = []
            for (project, commit), preview in self._active.items():
                if preview.disposed:
                    continue
                info = preview.describe()
                if preview.disposed:
                    continue
                if isinstance(preview, StaticPreview) and not preview.thread.is_alive():
                    preview.close()
                    continue
                result.append(Source(project, "version", commit, getattr(preview, "process", None),
                                     preview=preview, url=info["url"]))
            return result

    def stop_service(self, source):
        with self._lock:
            current = self._active.get((source.project, source.name))
            if current is not source.preview or current.disposed:
                raise ValueError("预览已结束或已重启，请核对当前版本。")
            current.close()

    def release(self, project):
        with self._lock:
            for key in list(self._active):
                if key[0] == project:
                    self._active[key].close()
                    self._active.pop(key)

    def _start(self, repo: Path | None, profile: dict, project_id: str, commit: str,
               snapshot: tuple[Path, dict] | None) -> Preview:
        argv, health = self.catalog.launch(profile)
        instance = self.catalog.root / "instances" / project_id / commit
        data = instance / "data"
        if data.resolve() != data:
            raise ValueError("项目预览目录不能经过目录链接")
        data.mkdir(parents=True, exist_ok=True)
        # Git for Windows limits the length of checkout paths even with long-path support.
        temporary = TemporaryDirectory(prefix="fc-preview-")
        worktree = None
        try:
            workspace = Path(temporary.name).resolve() / "src"
            if snapshot is not None:
                source, version = snapshot
                freeze_input_tree(source, workspace, expected=version["accepted_sha256"])
            else:
                if repo is None:
                    raise ValueError("找不到预览所需的项目仓库。")
                worktree = GitWorktree.create(repo, workspace, commit)
                workspace = worktree.path
            return Preview.launch(argv, workspace, preview_port(), health, data, temporary=temporary,
                                  worktree=worktree, memory_mb=2048)
        except BaseException:
            if worktree is not None:
                worktree.remove()
            temporary.cleanup()
            raise

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for preview in self._active.values():
                try:
                    preview.close()
                except (OSError, RuntimeError, subprocess.TimeoutExpired):
                    # A preview that fails to drain must not keep the server from closing.
                    pass
