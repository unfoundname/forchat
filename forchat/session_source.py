"""Bind ordinary search tools to a single session's selected project, without copying its checkout."""
from __future__ import annotations

import json
from pathlib import Path
from threading import RLock

from . import registry
from .atomic_file import ordinary_project_directory, ordinary_project_file
from .isolation import workspace, workspace_scope
from .project_input import git_entries, relative_project_file
from .workspace_scan import file_selection


class SessionSource:
    """Only expose the project selected by the host. Attachments stay in the interaction workspace."""

    def __init__(self, tasks, pid, base):
        self.tasks = tasks
        self.pid = pid
        self.base = base
        self.root: Path | None = None
        self._lock = RLock()
        self._listed = None
        self.inspected = False
        self.reads = []

    def _resolve(self):
        with self._lock:
            if self.root is None:
                version = self.base.get("baseRunId")
                if version:
                    root, _ = self.tasks.accepted_version(self.pid, version)
                else:
                    binding = self.tasks.binding(self.pid) or {}
                    if not binding.get("source"):
                        raise ValueError("项目尚未关联文件夹，可在侧栏项目菜单中关联。")
                    root = self.tasks.source_path(binding["source"])
                self._listed = git_entries(root) if not version else None
                self.root = root
            return self.root

    def visible(self, path):
        try:
            root = self._resolve()
            relative = path.relative_to(root)
            if relative.parts:
                if relative.parts[0].casefold() == "forchat-input":
                    return False
                if relative_project_file(root, relative.as_posix()) is None:
                    return False
                if self._listed is not None and relative not in self._listed:
                    return False
            if path.is_dir():
                return ordinary_project_directory(root, relative) is not None
            return ordinary_project_file(root, relative) is not None
        except (ValueError, RuntimeError, OSError):
            return False

    def _invoke(self, name, raw):
        args = json.loads(raw or "{}")
        if not isinstance(args, dict) or not isinstance(args.get("path", "."), str):
            raise ValueError("请使用项目相对路径。")
        requested = args.get("path", ".").replace("\\", "/")
        if requested.startswith("attachments/") and name == "read":
            child = relative_project_file(workspace(), requested)
            if child and (workspace() / child).is_file() and ordinary_project_file(workspace(), child):
                return registry.execute(name, raw)
        root = self._resolve()
        if requested in ("", ".", "./"):
            relative = Path(".")
        else:
            relative = relative_project_file(root, requested)
        if relative is None or not self.visible(root / relative):
            raise ValueError("项目内没有该可读路径，请先用 glob 或 read 核对。")
        args["path"] = relative.as_posix()
        token = file_selection.set(self.visible)
        try:
            with workspace_scope(root):
                result = registry.execute(name, json.dumps(args, ensure_ascii=False))
            if not result.startswith("错误"):
                self.inspected = True
                if name == "read" and (root / relative).is_file():
                    location = relative.as_posix()
                    if isinstance(args.get("offset"), int) and args["offset"] > 1:
                        location += ":" + str(args["offset"])
                    with self._lock:
                        if location not in self.reads:
                            self.reads.append(location)
            return result.replace(str(root), ".")
        finally:
            file_selection.reset(token)

    def _bind(self, name):
        def run(raw):
            try:
                return self._invoke(name, raw)
            except (ValueError, RuntimeError, LookupError, OSError) as exc:
                return f"错误：{exc}"

        run.context_bound = True
        run.parallel_safe = registry.REGISTRY[name].parallel_safe
        return registry.REGISTRY[name].to_spec(), run

    def tools(self):
        from . import tools  # noqa: F401
        return {name: self._bind(name) for name in ("read", "glob", "grep")}
