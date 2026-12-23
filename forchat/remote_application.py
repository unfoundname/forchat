"""Receiver-owned portable releases. The remote caller cannot supply commands or working paths."""

from __future__ import annotations

import os
import platform
import shutil
import socket
import stat
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import TemporaryDirectory
from threading import Event, RLock
from time import monotonic, sleep, time
from zipfile import BadZipFile, ZipFile

from .atomic_file import ordinary_project_file
from .memory_store import contains_memory_credential
from .preview_process import Preview
from .project_deploy_transport import MAX_ARCHIVE, SHA256, VERSION_ID, file_digest
from .project_state import read_project_state, write_project_state
from .secrets_runtime import redact_secrets
from .tools._windows_python import python_fallback

MAX_CONTENT = 2 * 1024**3
MAX_FILES = 30000
OPERATIONS = {"probe", "status", "start", "stop", "restart", "publish", "rollback"}


def relative_name(value):
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 512
        or "\\" in value
        or ":" in value
        or any(not c.isprintable() for c in value)
    ):
        raise ValueError("请使用包内普通相对路径。")
    path = PurePosixPath(value)
    if (
        not path.parts
        or path.is_absolute()
        or path.as_posix() != value
        or any(
            p == ".."
            or p.endswith((" ", "."))
            or PureWindowsPath(p).is_reserved()
            or p.casefold() in {".git", ".forchat"}
            for p in path.parts
        )
    ):
        raise ValueError("部署包路径越界或不兼容。")
    return value


def entry_name(value):
    entry = relative_name(value)
    if Path(entry).suffix.casefold() not in {".exe", ".py", ".js", ".mjs", ".cjs"}:
        raise ValueError("接收端入口支持 EXE、Python 或 Node.js 文件。")
    return entry


def _command(entry: Path):
    ext = entry.suffix.casefold()
    if ext == ".exe":
        if os.name != "nt":
            raise ValueError("Windows EXE 需要 Windows 接收端。")
        return [str(entry)]
    if ext == ".py":
        python = sys.executable
        if getattr(sys, "frozen", False):
            python = python_fallback("python3", shutil.which("python3")) or python_fallback(
                "python", shutil.which("python")
            )
        if not python:
            raise ValueError("接收机未安装 Python。")
        return [python, "-B", "-u", "-E", "-s", str(entry)]
    node = shutil.which("node")
    if not node:
        raise ValueError("接收机未安装 Node.js。")
    return [node, str(entry)]


def _unpack(package: Path, folder: Path, entry: str) -> Path:
    seen = set()
    with ZipFile(package) as archive:
        members = archive.infolist()
        if len(members) > MAX_FILES or sum(item.file_size for item in members) > MAX_CONTENT:
            raise ValueError("部署包展开超过 2 GiB 或 30000 项。")
        for item in members:
            name = relative_name(item.filename.removesuffix("/"))
            kind = stat.S_IFMT(item.external_attr >> 16)
            if (
                name.casefold() in seen
                or kind not in (0, stat.S_IFREG, stat.S_IFDIR)
                or item.orig_filename != item.filename
                or item.flag_bits & 1
            ):
                raise ValueError("部署包内有重名、链接、加密或特殊文件。")
            seen.add(name.casefold())
            target = folder / name
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item) as src, target.open("xb") as dest:
                shutil.copyfileobj(src, dest, 256 * 1024)
    path = ordinary_project_file(folder, Path(entry))
    if not path:
        raise ValueError(f"包内缺少接收端指定的入口 {entry}。")
    return path


class _Process(Preview):
    def healthy(self):
        if self.port:
            return super().healthy()
        return not self.disposed and self.process.poll() is None and monotonic() - self.started >= 1


class ApplicationHost:
    """Own one application process tree, retaining only verified ZIPs across sessions."""

    def __init__(self, root: Path, entry: str, port: int = 0, health: str = "/"):
        self.root = root
        self.entry = entry_name(entry) if entry != "" else ""
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("应用端口应为 0 到 65535，桌面应用用 0。")
        if (
            not isinstance(health, str)
            or not health.startswith("/")
            or health.startswith("//")
            or len(health) > 256
            or not health.isascii()
            or any(ord(c) <= 32 for c in health)
        ):
            raise ValueError("请填写本机 HTTP 检查路径。")
        self.port, self.health = port, health
        self._gate = RLock()
        self._process = None
        self._started = None
        self._closed = Event()
        self._state = root / "release.json"
        self._running = root / "runtime"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "data").mkdir(exist_ok=True)

    def _info(self):
        if not self._process:
            return {"status": "stopped", "log": ""}
        view = self._process.describe()
        view.pop("url", None)
        if view["status"] == "ready":
            view["status"] = "running"
        if view["status"] == "running" and self.port and not self._process.healthy():
            view["status"] = "unhealthy"
        log = redact_secrets(view["log"])
        view["log"] = "\n".join(
            "«已隐藏凭据»" if contains_memory_credential(line) else line for line in log.splitlines()
        )[-6000:]
        return {
            **view,
            "startedAt": self._started,
            "pid": None if self._process.disposed else self._process.process.pid,
        }

    def _stop(self):
        if self._process:
            self._process.close()

    def local_status(self):
        if not self._gate.acquire(blocking=False):
            return {"busy": True}
        try:
            record = read_project_state(self._state) or {}
            return {"current": record.get("current"), "process": self._info()}
        finally:
            self._gate.release()

    def close(self):
        self._closed.set()
        with self._gate:
            self._stop()

    def _start(self, release):
        if not release:
            raise ValueError("请先部署一个版本。")
        if release.get("entry") != self.entry:
            raise ValueError("接收入口已变化，请按原入口重新授权。")
        archive = self.root / (release["archiveSha256"] + ".zip")
        if (
            not SHA256.fullmatch(release["archiveSha256"])
            or archive.resolve() != archive
            or not archive.is_file()
            or file_digest(archive) != release["archiveSha256"]
        ):
            raise ValueError("接收端部署包未通过摘要核对。")
        self._running.mkdir(exist_ok=True)
        temp = TemporaryDirectory(prefix="app-", dir=self._running)
        try:
            directory = Path(temp.name)
            command = _command(_unpack(archive, directory, self.entry))
            self._stop()
            if self._closed.is_set():
                raise ValueError("接收端已关闭。")
            if self.port:
                with socket.socket() as probe:
                    if os.name == "nt":
                        probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    else:
                        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    try:
                        probe.bind(("127.0.0.1", self.port))
                    except OSError:
                        raise ValueError("本机应用端口被占用或不可用，未启动程序。") from None
            self._started = time()
            self._process = _Process.launch(
                command, directory, self.port, self.health, self.root / "data", temporary=temp
            )
        except BaseException:
            temp.cleanup()
            raise
        deadline = monotonic() + 25
        while monotonic() < deadline and not self._closed.is_set():
            info = self._info()
            if info["status"] == "running":
                return
            if info["status"] == "failed":
                raise ValueError(info.get("error") or "应用启动失败。")
            sleep(0.1)
        self._stop()
        raise ValueError("应用未在 25 秒内通过健康检查。")

    def _stage(self, request, package):
        record = request.get("release")
        sha = request.get("archiveSha256")
        if (
            not isinstance(record, dict)
            or not isinstance(sha, str)
            or not SHA256.fullmatch(sha)
            or any(not isinstance(record.get(k), str) for k in ("versionId", "version", "digest"))
            or not VERSION_ID.fullmatch(record["versionId"])
            or not SHA256.fullmatch(record["digest"])
            or request.get("versionId", record["versionId"]) != record["versionId"]
            or not 1 <= len(record["version"]) <= 30
            or not package
            or not 0 < package.stat().st_size <= MAX_ARCHIVE
        ):
            raise ValueError("应用版本或部署包信息无效。")
        target = self.root / (sha + ".zip")
        with TemporaryDirectory(dir=self.root) as temp:
            stage = Path(temp) / "bundle.zip"
            shutil.copyfile(package, stage)
            if file_digest(stage) != sha:
                raise ValueError("上传文件与发布摘要不符。")
            stage.replace(target)
        return {
            **{k: record[k] for k in ("versionId", "version", "digest")},
            "archiveSha256": sha,
            "entry": self.entry,
        }

    def _discard(self, obsolete, retained):
        if not obsolete:
            return
        digest = obsolete.get("archiveSha256")
        if (
            isinstance(digest, str)
            and SHA256.fullmatch(digest)
            and not any(item and item["archiveSha256"] == digest for item in retained)
        ):
            try:
                (self.root / (digest + ".zip")).unlink(missing_ok=True)
            except OSError:
                # A delayed delete must not invalidate a successful activation.
                pass

    def perform(self, request, package: Path | None = None):
        with self._gate:
            if self._closed.is_set():
                raise ValueError("接收端已关闭。")
            action, owner = request.get("action"), request.get("projectId")
            if (
                not isinstance(action, str)
                or action not in OPERATIONS
                or not isinstance(owner, str)
                or not VERSION_ID.fullmatch(owner)
            ):
                raise ValueError("未知操作或项目编号。")
            state = read_project_state(self._state) or {"owner": owner, "current": None, "previous": None}
            if state["owner"] != owner:
                raise ValueError("该接收位置已绑定另一个项目。")
            if not self.entry and action not in ("probe", "status"):
                raise ValueError("接收端未开启应用部署和运行。")
            current, previous = state["current"], state["previous"]
            response = {
                "system": platform.system(),
                "hostname": platform.node(),
                "entry": self.entry,
                "current": current,
                "previous": previous,
                "status": "connected",
                "checks": [],
            }
            if action not in ("probe", "status") and request.get("expectedVersionId") != (current or {}).get(
                "versionId"
            ):
                raise ValueError("接收端版本已变化，请重新连接核对。")
            if action == "stop":
                self._stop()
            elif action == "restart" or (
                action == "start" and self._info()["status"] not in ("running", "starting")
            ):
                self._start(current)
            elif action in ("publish", "rollback"):
                candidate = self._stage(request, package) if action == "publish" else previous
                if (
                    not candidate
                    or action == "rollback"
                    and request.get("versionId", candidate["versionId"]) != candidate["versionId"]
                ):
                    raise ValueError("接收端没有匹配的回滚版本。")
                checks = response["checks"]
                checks.append({"phase": "package", "ok": True})
                original = self._process
                try:
                    self._start(candidate)
                    updated = {
                        "owner": owner,
                        "current": candidate,
                        "previous": current if candidate != current else previous,
                    }
                    write_project_state(self._state, updated)
                    self._discard(previous, (candidate, updated["previous"]))
                    response.update(
                        current=candidate,
                        previous=updated["previous"],
                        status="published" if action == "publish" else "rolled_back",
                    )
                    checks.append({"phase": action, "ok": True})
                except (ValueError, OSError, RuntimeError, BadZipFile) as exc:
                    self._discard(candidate, (current, previous))
                    checks.append({"phase": action, "ok": False})
                    response.update(status="failed", error=str(exc)[:280])
                    if current and not self._closed.is_set():
                        try:
                            if self._process is not original or self._info()["status"] != "running":
                                self._start(current)
                            checks.append({"phase": "restore", "ok": True})
                            response["status"] = "rolled_back"
                        except (ValueError, OSError, RuntimeError, BadZipFile):
                            checks.append({"phase": "restore", "ok": False})
                            response["error"] += " 上一版本也未恢复。"
                    else:
                        self._stop()
            return {**response, "process": self._info()}
