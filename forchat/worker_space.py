"""A project-local handle for one runtime-owned Worker checkout and delivery."""
from __future__ import annotations

import re
from contextlib import contextmanager, suppress
from pathlib import Path
from uuid import uuid4

from .atomic_file import ordinary_project_directory
from .console_channel import _BUSY, ConsoleConflict
from .primitives.store import EventLog
from .primitives.worker_events import project_worker_events
from .project_documents import project_path
from .project_source_http import visible_project_file
from .project_working_directory import (
    live_worktree_factory,
    project_worktrees_root,
    read_workspace_binding,
    resolve_snapshot_workspace,
)
from .secrets_runtime import redact_secrets
from .workflow_package import SAFE_ID
from .workflows.dispatch_paths import registered_slice


class WorkerSpace:
    @classmethod
    def live(cls, group, runtime, worker):
        return cls(group, runtime.dir, runtime.workspace.root, runtime.worktree_factory,
                   worker.id, worker.delivery, worker.task or worker.template, worker.dispatch_preflight or {},
                   worker.workspace_path, instance=worker)

    def __init__(self, group, run_dir, base, factory, worker, delivery, title, binding, assigned, *, instance=None):
        self.id = uuid4().hex
        self.group = group
        self.run = run_dir.name
        self.worker = worker
        self.delivery = delivery
        self._instance = instance
        self.archived = instance is None
        self._title = " ".join(redact_secrets(title or worker).split())[:46]
        self._factory = factory
        self._base = Path(base)
        self._assigned = Path(assigned or self._base)
        self._tree = binding.get("slice_checkout") or binding.get("tool_directory")
        self._last = None
        self._root = self._resolve(run_dir)
        info = self._root.stat()
        self._identity = info.st_dev, info.st_ino
        self._pinned = self._root != self._base and self._factory is not None
        self._shared = self._root == self._base
        self._snapshot = self._base != group.root
        self._writable = not self._snapshot and not binding.get("tool_directory") and not self.archived
        self.closed = self.archived
        self.current = True

    def _resolve(self, run_dir):
        root = self.group.root
        if self._base != root:
            recorded = resolve_snapshot_workspace(run_dir)
            if self._base != recorded and self._base != run_dir.resolve() / "workspace":
                raise ValueError("本轮工作目录没有关联到当前项目。")
            if recorded and not recorded.is_relative_to(project_worktrees_root(root, self.run)):
                raise ValueError("项目快照绑定已变化。")
        if self._tree and (not isinstance(self._tree, str) or Path(self._tree).anchor):
            raise ValueError("工作树绑定须使用相对路径。")
        candidate = self._base / self._tree if self._tree else self._assigned
        if candidate == self._base:
            return candidate
        if not candidate.is_relative_to(self._base):
            raise ValueError("工作树已不属于本轮工作目录。")
        relative = candidate.relative_to(self._base)
        if ".." in relative.parts or ordinary_project_directory(self._base, relative) is None:
            raise ValueError("Worker 工作目录不可用。")
        if self._factory is not None:
            return registered_slice(self._factory, self._base, relative)
        if self._tree or candidate != project_worktrees_root(root, self.run) / self.worker:
            raise ValueError("未找到可信的工作树绑定。")
        return candidate

    @classmethod
    def history(cls, group, tasks, run):
        """Use existing dispatch records. Never open a path supplied by the renderer."""
        if not isinstance(run, str) or not SAFE_ID.fullmatch(run):
            raise ValueError("无效运行编号")
        directory = tasks.manager.runs_root.resolve() / run
        if not directory.is_dir() or directory.resolve() != directory:
            raise LookupError("未找到运行记录")
        if not any(s.get("project_id") == group.project and run in s.get("run_ids", ())
                   for s in tasks.sessions.list_sessions()):
            raise LookupError("运行与项目不匹配")
        record = read_workspace_binding(directory)
        if not record:
            return
        if record.get("mode") == "live" and record.get("project_id") == group.project:
            base = group.root
            factory = live_worktree_factory(base, directory, True, True)
        elif record.get("mode") == "snapshot" and record.get("source") == str(group.root):
            from .worktree import GitWorktreeFactory

            base = resolve_snapshot_workspace(directory)
            if not base:
                return
            factory = GitWorktreeFactory(base, base / ".worktrees")
        else:
            return
        if not factory or not factory.target_root.is_dir():
            return
        paths = {}

        def journal():
            for event in EventLog.iter_existing(directory, require_complete=True):
                if (event.get("type") == "tool_call" and event.get("tool") in ("write", "edit", "write_file", "edit_file")
                        and isinstance(event.get("effective_path"), str)):
                    paths[event.get("worker_id")] = event["effective_path"]
                yield event

        view = project_worker_events(journal())
        if not view.finished:
            return
        for key, data in view.workers.items():
            binding = (data.get("created") or {}).get("dispatch_preflight") or {}
            tree = binding.get("slice_checkout")
            if not tree or not data.get("done"):
                continue
            with suppress(ValueError, OSError, RuntimeError):
                space = cls(group, directory, base, factory, key, data["delivery"],
                            data.get("name") or data["task"], binding, None)
                if key in paths:
                    with suppress(ValueError):
                        relative = (base / paths[key]).relative_to(space._root)
                        space._last = project_path(space._root, relative.as_posix()).as_posix()
                yield space

    def root(self) -> Path:
        """Revalidate the live directory and Git's back-reference on every access."""
        try:
            path = self._root
            stat = path.stat()
            if (not self.current or path.resolve(strict=True) != path or not path.is_dir()
                    or (stat.st_dev, stat.st_ino) != self._identity):
                raise ValueError
            if self._pinned:
                registered_slice(self._factory, self._base, path.relative_to(self._base))
            return path
        except (OSError, RuntimeError, ValueError) as exc:
            raise LookupError("该轮工作树已移除或绑定已变化，请重新选择 Worker。") from exc

    def _recent_file(self):
        if not self._instance:
            return self._last
        for name in reversed(self._instance.written_paths):
            path = self._base / name
            if not path.is_relative_to(self._root):
                continue
            try:
                relative = project_path(self._root, path.relative_to(self._root).as_posix())
            except ValueError:
                continue
            if relative.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".pdf", ".zip", ".exe"):
                return relative.as_posix()
        return None

    def bind(self, shell):
        try:
            return self.group.attach_worker(self.run, self._instance, shell, space=self)
        except LookupError:
            return None

    def preview(self):
        """Only follow a local HTTP endpoint owned by this exact Worker delivery."""
        root = self.root()
        status = self.group.services.view(self.group.project, space=self.id)["serviceStatus"]
        with self.group.changed:
            channel = self.group.channels.get(self.id)
            output = "".join(row["text"] for row in list(channel.lines)[-120:]
                             if row["kind"] in ("stdout", "stderr")) if channel else ""
            server = channel and any("http.server" in row["text"] for row in channel.lines
                                     if row["kind"] in ("command", "manual"))
        output = re.sub(r"\x1b\[[\d;:?]*[ -/]*[@-~]", "", output)
        links, listeners = [], []
        for service in status["services"]:
            if service["stopping"] or service["error"] or status["error"]:
                continue
            for member in service["members"]:
                for address in member["ports"]:
                    if address["protocol"] != "TCP":
                        continue
                    host, port = address["host"], address["port"]
                    if host not in ("::", "::1", "127.0.0.1", "0.0.0.0"):
                        continue
                    local = "[::1]" if ":" in host else "127.0.0.1"
                    endpoint = f"http://{local}:{port}/"
                    if endpoint not in listeners:
                        listeners.append(endpoint)
                    match = re.search(r"(?i)\b(https?)://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\]):"
                                      + str(port) + r"(?!\d)", output)
                    trusted = service["url"] == endpoint
                    known_http = server and member["name"].lower().startswith("python")
                    if match or trusted or known_http:
                        url = f"{match[1] if match else 'http'}://{local}:{port}/"
                        if url != endpoint:
                            listeners[listeners.index(endpoint)] = url
                        if url not in links:
                            links.append(url)
        result = {"urls": links, "listeners": listeners}
        if links:
            return result
        candidates = ["index.html", "public/index.html", "src/index.html"]
        recent = self._recent_file()
        if recent and recent.lower().endswith((".html", ".htm")):
            candidates.append(recent)
        for name in candidates:
            with suppress(FileNotFoundError, ValueError):
                path = visible_project_file(root, project_path(root, name))
                if path:
                    return {**result, "file": name, "revision": str(path.stat().st_mtime_ns)}
        return result

    def finish(self):
        with self.group.changed:
            self._last = self._recent_file()
            self._instance = None
            self.closed = True
            self.group.prune_terminals()
            self.group.notify()

    def summary(self):
        channel = self.group.channels.get(self.id)
        if channel:
            self._title = channel.title
        control = channel.control if channel else "finished" if self.closed else "worker"
        return {
            "id": self.id, "worker": self.worker, "run": self.run, "delivery": self.delivery,
            "name": self._title if self._title.startswith(self.worker+" · ") else f"{self.worker} · {self._title}",
            "kind": "worktree" if not self._shared else "snapshot" if self._snapshot else "shared",
            "directory": self._root.name, "lastFile": self._recent_file(), "control": control,
            "current": self.current, "archived": self.archived,
            "terminal": channel.id if channel else None,
            "generation": channel.generation if channel else None,
            "canWrite": bool(self.current and self._writable and not self.closed and control == "operator"),
            "canTakeOver": bool(channel and channel.local and channel.shell and channel.shell.pid
                                and control == "worker" and self._writable),
        }

    @contextmanager
    def mutation(self, generation):
        with self.group.changed:
            channel = self.group.channels.get(self.id)
            if (not channel or not self.summary()["canWrite"] or channel.ending.is_set()
                    or type(generation) is not int or generation != channel.generation):
                raise ConsoleConflict("请先接管对应的 Worker，确认本轮控制权后再保存。")
            if channel.state in _BUSY or channel.changing:
                raise ConsoleConflict("请等待当前终端或文件操作结束。")
            channel.changing = True
        saved = False
        try:
            yield self.root()
            saved = True
        finally:
            with self.group.changed:
                channel.changing = False
                if saved:
                    channel.workspace_changes += 1
                self.group.notify()
