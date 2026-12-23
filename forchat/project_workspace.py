"""Local, owner-authenticated operations on the working copy, separate from run snapshots."""

from __future__ import annotations

import hmac
import json
import os
import time
from collections import defaultdict
from contextlib import contextmanager, suppress
from subprocess import SubprocessError
from threading import Lock, RLock
from urllib.parse import parse_qs, urlsplit

from .project_console import ConsoleConflict, ProjectConsole
from .project_documents import WorkspaceConflict, document
from .project_git_actions import git_workspace
from .project_services import ProjectServices
from .project_source_http import project_directory, serve_source
from .trigger_http import _read_json
from .trigger_rule_http import local_request


class ProjectWorkspace:
    def __init__(self, tasks):
        self.tasks = tasks
        self._key = os.environ.get("FORCHAT_WORKSPACE_TOKEN", "")
        self._guard = Lock()
        self.locks = defaultdict(RLock)
        self._consoles = {}
        self._closed = False
        self.services = ProjectServices(tasks.manager, self._groups)

    def _groups(self):
        with self._guard:
            return self._consoles.copy()

    def track_run(self, project, run_id, runtime):
        self.services.track_run(project, run_id)
        if not self._key and not self.tasks.manager.token:
            return

        @contextmanager
        def attach(worker):
            try:
                desk = self.console(project).register(runtime, worker)
            except (LookupError, ValueError, OSError, RuntimeError):
                # A closed or unbound desktop must not prevent unattended execution.
                desk = None
            try:
                yield desk
            finally:
                if desk:
                    desk.finish()

        runtime.worker_workspace = attach

    def available(self, handler):
        # No unauthenticated shell on the loopback API. Electron adds this header only
        # for the trusted top frame. An explicitly authenticated local CLI can opt in.
        if not local_request(handler):
            return False
        if self._key:
            token = handler.headers.get("X-ForChat-Workspace-Token", "")
            return token.isascii() and hmac.compare_digest(token, self._key)
        return bool(self.tasks.manager.token and handler._authorized())

    def console(self, pid):
        with self._guard:
            if self._closed:
                raise WorkspaceConflict("本机服务正在关闭。")
            root = project_directory(self.tasks, pid, active_only=True)
            if pid not in self._consoles:
                store = getattr(self.tasks.manager, "settings_store", None)
                self._consoles[pid] = ProjectConsole(root, pid, self.services,
                                                     terminal_provider=store.terminal if store else None)
            return self._consoles[pid]

    def release(self, pid):
        with self._guard:
            group = self._consoles.pop(pid, None)
        if group:
            group.close()
        self.services.release(pid)

    def close(self):
        with self._guard:
            self._closed = True
            groups = list(self._consoles.values())
            self._consoles.clear()
        self.services.close()
        for group in groups:
            group.close()

    def request(self, pid, endpoint, data, write, space=None):
        if endpoint == "spaces" and not space and not write and set(data) == {"runId"}:
            return {"restored": self.console(pid).restore(self.tasks, data["runId"])}
        if endpoint == "source" and space and not write:
            return {"source": str(space.root())}
        if endpoint == "preview" and space and not write:
            return space.preview()
        if endpoint == "services":
            if space and write:
                raise WorkspaceConflict("Worker 服务由所属任务管理。")
            if write:
                return self.services.perform(pid, data)
            return self.services.view(pid, space=space.id if space else None)
        if endpoint == "console":
            group = space.group if space else self.console(pid)
            if space and (data.get("id" if write else "selected", space.id) != space.id
                          or write and data.get("action") == "new"):
                raise WorkspaceConflict("终端与选中的 Worker 不一致。")
            if write:
                return group.perform(data)
            return group.snapshot(data.get("selected"), space=space.id if space else None)
        root = space.root() if space else project_directory(self.tasks, pid, active_only=True)
        with self.locks[root]:
            if space and write:
                generation = data.pop("generation", None)
                if endpoint not in ("document", "git"):
                    raise ValueError("不支持该工作区操作。")
                if endpoint == "git" and data.get("action") not in ("stage", "unstage", "commit"):
                    raise WorkspaceConflict("Worker 工作树已绑定分支，只能暂存、取消暂存和提交。")
                with space.mutation(generation) as verified:
                    if endpoint == "document":
                        return document(verified, data, True)
                    return _worker_git(verified, data, True)
            if endpoint == "document":
                return document(root, data, write)
            if endpoint == "git":
                if space:
                    return _worker_git(root, data, False)
                active = False
                if write and (self.tasks.binding(pid) or {}).get("active_run_id"):
                    state = self.tasks._state(self.tasks._directory(pid)) or {}
                    active = (state.get("active_base") or {}).get("base_mode") == "working-directory"
                return git_workspace(root, data, write, active=active)
        raise ValueError("未知工作区操作。")


def _worker_git(root, data, write):
    state = git_workspace(root, data, write, active=True)
    if "branches" in state:
        state["branches"] = [row for row in state["branches"] if row["name"] == state.get("branch")]
        state["remotes"] = []
    return state


def _stream(handler, group, selected, space=None):
    """Send the server's initial snapshot, then append log lines without replaying the buffer."""
    handler.close_connection = True
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
    handler.send_header("Cache-Control", "private, no-store")
    handler.send_header("Connection", "close")
    handler.end_headers()
    seen = None
    last_seq = None
    with suppress(ConnectionError, OSError, ConsoleConflict):
        while not group.closed:
            state = group.snapshot(selected, space=space)
            rev = state["revision"]
            key = state["log"]
            lines = state["lines"]
            if (
                key == seen
                and last_seq is not None
                and lines
                and lines[0]["seq"] <= last_seq + 1 <= lines[-1]["seq"] + 1
            ):
                state["lines"] = [row for row in lines if row["seq"] > last_seq]
                state["append"] = True
            seen = key
            last_seq = lines[-1]["seq"] if lines else None
            payload = json.dumps(state, ensure_ascii=True, separators=(",", ":")).encode("ascii")
            handler.wfile.write(b"data: " + payload + b"\n\n")
            handler.wfile.flush()
            with group.changed:
                group.changed.wait_for(lambda: group.closed or group.revision != rev, timeout=2)
            if not group.closed and group.revision != rev:
                time.sleep(0.065)


def workspace_http(handler, service, pid, endpoint, write, *, space_id=None, history=None):
    if not service or not service.available(handler):
        handler.close_connection = True
        handler._json(403, {"error": "请在本机 ForChat 桌面工作区操作。"})
        return True
    try:
        space = service.console(pid).space(space_id) if space_id is not None else None
        if write:
            data = _read_json(handler, max_bytes=12 * 1024 * 1024 if endpoint == "document" else 100_000)
            if data is None:
                return True
        else:
            query = parse_qs(
                urlsplit(handler.path).query, keep_blank_values=True, errors="strict", max_num_fields=8
            )
            if any(len(values) != 1 for values in query.values()):
                raise ValueError("工作区参数重复。")
            data = {key: values[0] for key, values in query.items()}
            if space and endpoint in ("repository", "repository-file"):
                return serve_source(handler, space.root(), endpoint)
            if space and endpoint == "git-history":
                handler._json(200, history(handler, service.tasks.manager, service.tasks.sessions, pid, space.root()))
                return True
            if endpoint == "stream":
                if space and data.get("selected", space.id) != space.id:
                    raise WorkspaceConflict("终端与选中的 Worker 不一致。")
                _stream(handler, space.group if space else service.console(pid), data.get("selected"), space_id)
                return True
        response = service.request(pid, endpoint, data, write, space)
        handler._json(200, response)
    except LookupError as exc:
        handler._json(404, {"error": str(exc)[:300]})
    except (WorkspaceConflict, ConsoleConflict, FileExistsError) as exc:
        handler._json(409, {"error": str(exc)[:450]})
    except FileNotFoundError:
        handler._json(404, {"error": "找不到此项目文件或程序。"})
    except ValueError as exc:
        handler._json(400, {"error": str(exc)[:500]})
    except (OSError, RuntimeError, SubprocessError) as exc:
        handler._json(503, {"error": str(exc)[:350] or "工作区服务不可用。"})
    return True
