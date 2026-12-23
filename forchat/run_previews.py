"""An executing run owns live HTTP previews across worker and review boundaries."""
from __future__ import annotations

import json
import subprocess
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from time import monotonic

from . import exec as processes
from .atomic_file import ordinary_project_file
from .check_evidence import candidate_fingerprints
from .isolation import LocalDevelopment, current, memory_limit, run_job, visual_worktree
from .node_check_entries import install_directories, project_script
from .preview_process import LOOPBACK, STARTUP_SECONDS, Preview, preview_port
from .preview_spec import PreviewSpec
from .secrets_runtime import redact_secrets
from .worktree import git_at


@dataclass
class _Group:
    revision: str
    spec: PreviewSpec
    command: tuple[str, ...]
    instances: list[Preview]
    owner: str
    cwd: Path
    inputs: dict
    data: Path
    ready: bool = False
    space: str | None = None

    def current(self, revision):
        return (self.ready and self.revision == revision
                and all(p.current() for p in self.instances)
                and candidate_fingerprints(self.cwd, list(self.inputs)) == self.inputs)

    def links(self):
        return [f"http://{LOOPBACK}:{p.port}/" for p in self.instances]


_SCOPE: ContextVar[tuple | None] = ContextVar("forchat_preview_owner", default=None)


def _revision(work):
    if not (work / ".git").exists():
        return ""
    result = git_at(work, "rev-parse", "HEAD", timeout=10)
    if result.returncode:
        raise ValueError("无法核对预览提交")
    return result.stdout.strip()


class RunPreviews:
    def __init__(self, log):
        self.log = log
        self._groups = {}
        self._workers = {}
        self._suspended = {}
        self._ports = {}
        self._lock = threading.RLock()
        self._closing = threading.Event()
        self._temp = None

    @contextmanager
    def scope(self, worker, stopped, space=None):
        token = _SCOPE.set((self, worker, stopped, space))
        with processes.worker_processes() as children:
            with self._lock:
                self._workers[children] = worker.id, space
            try:
                yield
            finally:
                with self._lock:
                    self._workers.pop(children, None)
                _SCOPE.reset(token)

    def service_processes(self):
        """Worker shells end at handoff. Managed previews outlive them until the run closes."""
        with self._lock:
            rows: list[tuple[str, str, object, str | None, str | None]] = [("worker", worker, proc, space, None) for children, (worker, space) in self._workers.items()
                    for proc in children()]
            rows.extend(("run", group.owner, preview.process, group.space,
                         f"http://{LOOPBACK}:{preview.port}/" if group.ready else None)
                        for group in self._groups.values() for preview in group.instances)
            return rows

    def _discard(self, key):
        group = self._groups.pop(key, None)
        if group:
            for process in group.instances:
                error = ""
                try:
                    process.close()
                except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    error = redact_secrets(str(exc))[:300]
                self.log.append("preview_stopped", worker_id=group.owner, name=group.spec.name,
                                port=process.port, commit=group.revision, error=error)

    def before_install(self, worker, root, work):
        """Release only the managed processes that can hold this checkout's native packages."""
        with self._lock:
            for key, group in list(self._groups.items()):
                if (key[0] == root and group.owner == worker.id and group.ready
                        and (group.cwd == work or group.cwd.is_relative_to(work))):
                    self._suspended[key] = group
                    self._discard(key)

    def close(self):
        self._closing.set()
        with self._lock:
            for children in self._workers:
                for proc in children():
                    try:
                        processes.kill_tree(proc)
                    except OSError:
                        pass
            for key in list(self._groups):
                self._discard(key)
            self._suspended.clear()
            if self._temp:
                self._temp.cleanup()
                self._temp = None

    def active(self, work):
        if work is None or not self._groups:
            return {}
        with self._lock:
            matches = [k for k in self._groups if k[0] == work]
            if not matches:
                return {}
            try:
                rev = _revision(work)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                return {}
            result = {}
            for key in matches:
                group = self._groups[key]
                if not group.ready:
                    continue
                if not group.current(rev):
                    self._discard(key)
                else:
                    result[group.spec.name] = group.links()
            return result

    def authorizes(self, work, port):
        """Never reuse a slice's URL as evidence for another checkout or revision."""
        with self._lock:
            key = self._ports.get(port)
            if not key:
                return None
            if work is None or key[0] != work or self._closing.is_set():
                return False
            group = self._groups.get(key)
            if not group or not group.current(_revision(work)):
                return False
            return any(p.port == port for p in group.instances)

    def start(self, worker, root, work, argv, entry, spec, stopped, timeout, space=None):
        key = (root, spec.name)
        deadline = monotonic() + min(timeout, STARTUP_SECONDS)
        inputs = candidate_fingerprints(work, [entry])
        if not inputs:
            raise ValueError("预览脚本不在当前目录内，或已改变")
        revision = _revision(root)
        with self._lock:
            if self._closing.is_set() or stopped():
                raise ValueError("运行已停止")
            existing = self._groups.get(key)
            if existing is not None:
                if existing.owner != worker.id or not existing.ready:
                    raise ValueError("此工作树内已有 Worker 正在使用该预览名")
                if (existing.current(revision) and existing.command == tuple(argv) and existing.spec == spec
                        and existing.cwd == work and all(p.healthy() for p in existing.instances)):
                    existing.space = space
                    return existing
                self._discard(key)
            if not self._temp:
                self._temp = TemporaryDirectory(prefix="fc-run-preview-", ignore_cleanup_errors=True)
            prior = self._suspended.pop(key, None)
            reuse = (prior and prior.owner == worker.id and prior.cwd == work and prior.revision == revision
                     and prior.command == tuple(argv) and prior.spec == spec and prior.inputs == inputs)
            base = prior.data if reuse else Path(mkdtemp(dir=self._temp.name))
            group = _Group(revision, spec, tuple(argv), [], worker.id, work, inputs, base, space=space)
            self._groups[key] = group
        try:
            with self._lock:
                if self._closing.is_set():
                    raise ValueError("运行已停止")
                for number in range(1, spec.instances + 1):
                    data = base / str(number)
                    data.mkdir(exist_ok=True, parents=True)
                    port = preview_port()
                    command = spec.launch_arguments(argv, LOOPBACK, port, data, number)
                    proc = Preview.launch(command, work, port, spec.health, data, run_job=run_job(),
                                          memory_mb=memory_limit())
                    group.instances.append(proc)
                    self._ports[port] = key
            # Other worktrees can prepare, launch and use their previews while this
            # instance warms up. Publish a group only once every instance is ready.
            for number, process in enumerate(group.instances, 1):
                while True:
                    if stopped() or self._closing.is_set():
                        raise ValueError("已取消预览启动")
                    desc = process.describe()
                    if desc["status"] == "ready":
                        break
                    if desc["status"] == "failed" or monotonic() >= deadline:
                        reason = desc["error"] or "健康检查超时"
                        raise ValueError(f"{reason}，第 {number} 个实例 {spec.health}\n{desc['log'][-640:]}")
                    if actual := process.announced_port(desc["log"]):
                        with self._lock:
                            if self._closing.is_set() or self._groups.get(key) is not group:
                                raise ValueError("预览已取消")
                            self._ports.pop(process.port, None)
                            process.port = actual
                            process.discovered = True
                            self._ports[actual] = key
                        continue
                    self._closing.wait(.08)
            with self._lock:
                group.ready = True
                if stopped() or self._closing.is_set() or not group.current(_revision(root)):
                    raise ValueError("预览已取消或启动期间版本已变化")
                for number, process in enumerate(group.instances, 1):
                    self.log.append("preview_started", worker_id=worker.id, delivery=worker.delivery,
                                    name=spec.name, index=number, url=group.links()[number-1], commit=revision,
                                    port=process.port, health=spec.health, pid=process.process.pid)
            return group
        except BaseException:
            with self._lock:
                if self._groups.get(key) is group:
                    self._discard(key)
            raise


def preview_access(url):
    """A local browser grant only for the exact loopback origin managed by this run."""
    scope = _SCOPE.get()
    if not scope or url.hostname != LOOPBACK:
        return None
    try:
        allowed = scope[0].authorizes(visual_worktree(), url.port)
        if allowed is not None and (url.scheme != "http" or url.username or url.password):
            return False
        return allowed
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return False


def release_previews_for_install(work, command):
    scope = _SCOPE.get()
    if scope and isinstance(current(), LocalDevelopment) and (root := visual_worktree()):
        owner, worker, _, _ = scope
        for directory in set(install_directories(root, work, command)):
            owner.before_install(worker, root, directory)


def start_preview(work, command, spec, timeout, executable):
    scope = _SCOPE.get()
    if not scope or not isinstance(current(), LocalDevelopment):
        return "错误：托管预览只在本地开发运行中可用。"
    owner, worker, stopped, space = scope
    try:
        config = PreviewSpec.parse(spec, command)
        root = visual_worktree()
        if (not root or not work.is_relative_to(root)
                or ".worktrees" in work.relative_to(root).parts):
            raise ValueError("预览须使用本 Worker 的项目目录")
        entry = "package.json"
        if command[0] in ("python", "node"):
            path = Path(command[1])
            if (path.anchor or ".." in path.parts or ".worktrees" in path.parts or ".git" in path.parts
                    or path.suffix.lower() not in {".py", ".js", ".mjs", ".cjs", ".ts"}
                    or not ordinary_project_file(work, path)):
                raise ValueError("预览项目脚本不存在")
            entry = path.as_posix()
        elif not project_script(work, command[2]):
            raise ValueError("请指定 package.json 已声明的脚本")
        if not executable:
            raise ValueError("预览入口的运行环境不可用")
        proc = owner.start(worker, root, work, [executable, *command[1:]], entry, config, stopped, timeout, space)
        return json.dumps({"preview": config.name, "status": "ready", "urls": proc.links(),
                           "commit": proc.revision, "lifetime": "run"}, ensure_ascii=False)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        return "错误：预览未就绪，" + redact_secrets(str(exc))[:900]
