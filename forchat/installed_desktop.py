"""Move one installed-app case into an operator's interactive Windows session."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from sys import platform
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time
from uuid import uuid4

from .atomic_file import ordinary_project_file, read_regular_file, write_atomic_bytes
from .installed_delivery import installer_digest, publish_verified_installer
from .installed_guest import _overlaps, _plain_directory, _request_file, validate_guest_request
from .installed_windows_sandbox import _publish
from .primitives.store import execution_lock
from .remote_queue import RemoteQueue
from .secrets_runtime import redact_secrets
from .subproc import SandboxUnavailable
from .workflow_package import SAFE_ID


_QUEUE_DIRS = ("tasks", "leases", "results", "cancels", "suspects", "dead", "locks", "work")
_BROKER_LOCK = "desktop-broker.lock"
_DESKTOP_LOCK = "desktop-worker.lock"
_AGENT = "interactive-desktop"
_JOB_ID = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_JSON_LIMIT = 8 * 1024 * 1024
_INSTALL_ERROR_RESPONSE_GRACE = 40.0  # 30 seconds for Sandbox teardown, then the response exchange.


def _queue(root):
    if not root.is_absolute():
        raise ValueError("桌面验收队列必须使用已授权的本机绝对路径")
    _plain_directory(root)
    if platform == "win32":
        from ctypes import WinDLL, c_uint, c_wchar_p

        drive_type = WinDLL("kernel32").GetDriveTypeW
        drive_type.argtypes = [c_wchar_p]
        drive_type.restype = c_uint
        if drive_type(root.anchor) != 3:
            raise ValueError("桌面验收队列必须位于本机固定磁盘")
    for name in _QUEUE_DIRS:
        directory = root / name
        directory.mkdir(exist_ok=True)
        _plain_directory(directory)
    for name in (_BROKER_LOCK, _DESKTOP_LOCK):
        lock = root / name
        if os.path.lexists(lock) and ordinary_project_file(root, Path(name)) is None:
            raise ValueError("桌面验收锁必须是本机普通文件")
    # The operator grants spool access only to the broker and the fixed desktop action.
    return RemoteQueue(root, max_attempts=1)


def _payload(task_id, value):
    if not _JOB_ID.fullmatch(task_id) or not isinstance(value, dict):
        raise ValueError("桌面验收作业编号无效")
    deadline = value.get("deadline")
    fields = {"kind", "deadline"}
    if value.get("kind") == "install":
        fields.add("request_sha256")
        sha = value.get("request_sha256")
        if not isinstance(sha, str) or not _DIGEST.fullmatch(sha):
            raise ValueError("桌面验收入队请求缺少冻结摘要")
    elif value.get("kind") != "ready":
        raise ValueError("桌面验收作业类型无效")
    if set(value) != fields or type(deadline) not in (int, float) or not math.isfinite(deadline):
        raise ValueError("桌面验收作业期限无效")
    return value


def _reject_outstanding(queue):
    if any((queue.root / "leases").glob("*.json")):
        raise SandboxUnavailable("已有桌面验收被执行者领取，保留原作业")
    for path in (queue.root / "tasks").glob("*.json"):
        contents = read_regular_file(path, _JSON_LIMIT)
        value = _payload(path.stem, json.loads(contents or b"null"))
        if not queue.cancelled(path.stem) and time() < value["deadline"]:
            raise SandboxUnavailable("已有桌面验收等待领取，保留原作业")
        queue.cancel(path.stem)


def _matching_install_lease(queue, task_id, payload):
    try:
        directory = queue.root / "leases"
        path = ordinary_project_file(directory, Path(f"{task_id}.{_AGENT}.json"))
        data = read_regular_file(path, _JSON_LIMIT) if path else None
        lease = json.loads(data or b"null")
        return (isinstance(lease, dict) and lease.get("task_id") == task_id and lease.get("agent") == _AGENT
                and isinstance(lease.get("token"), str) and _JOB_ID.fullmatch(lease["token"]) is not None
                and lease.get("payload") == payload)
    except (OSError, RuntimeError, ValueError):
        return False


def _stage(request_path, work):
    _plain_directory(request_path.parent)
    request = _request_file(request_path)
    _, filename, _, _, _ = validate_guest_request(request)
    directory = work / "input"
    directory.mkdir(parents=True)
    expected = request["identity"]["installer_sha256"]
    publish_verified_installer(request_path.parent, request_path.parent / filename, expected, directory, filename)
    if installer_digest(directory / filename) != expected:
        raise ValueError("暂存安装器与冻结摘要不一致")
    body = json.dumps(request, ensure_ascii=False, allow_nan=False).encode("utf-8")
    write_atomic_bytes(directory / "request.json", body)
    return hashlib.sha256(body).hexdigest()


def _staged_request(work, expected):
    path = work / "input" / "request.json"
    _plain_directory(path.parent)
    before = read_regular_file(path, _JSON_LIMIT)
    if not before or hashlib.sha256(before).hexdigest() != expected:
        raise ValueError("桌面验收暂存请求发生变化")
    request = _request_file(path)
    formal, filename, exe, _, _ = validate_guest_request(request)
    if read_regular_file(path, _JSON_LIMIT) != before:
        raise ValueError("桌面验收暂存请求在读取期间发生变化")
    return request, formal, filename, exe


def _completed_digest(result):
    _plain_directory(result)
    body = read_regular_file(result / "measurement.json", _JSON_LIMIT)
    if not body:
        raise ValueError("桌面验收没有完成测量")
    return hashlib.sha256(body).hexdigest()


def _seal_result(work, request, exe, formal):
    # The spool is already private. A shallower stage keeps Windows screenshot
    # names and their content hashes away from process path length limits.
    with TemporaryDirectory(dir=work.parent.parent, prefix=".seal-") as temporary:
        stage = Path(temporary)
        accepted = stage / "result"
        _publish(work / "result", stage, accepted, request, exe, formal)
        return _completed_digest(accepted)


class DesktopSandboxBroker:
    """Submit through an owner-private spool and await only the matching desktop job."""

    def __init__(self, queue_root: Path, start: Callable[[], None], *, timeout: float):
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("桌面验收等待时间须为有限正数")
        self.queue = _queue(queue_root)
        self.start = start
        self.timeout = timeout

    def ready(self):
        self._request(min(self.timeout, 20.0))

    def launch(self, request_path: Path, output: Path) -> str:
        request_path, output = request_path.absolute(), output.absolute()
        _plain_directory(output.parent)
        if (os.path.lexists(output) or _overlaps(output, self.queue.root)
                or _overlaps(request_path.parent, self.queue.root) or _overlaps(output, request_path.parent)):
            raise ValueError("桌面验收输入、队列和输出须分离，输出须为新目录")
        return self._request(self.timeout, request_path, output)

    def _request(self, timeout, request_path=None, output=None):
        queue = self.queue
        task_id = uuid4().hex
        work = queue.root / "work" / task_id
        end = monotonic() + timeout
        value = {"kind": "ready" if request_path is None else "install", "deadline": time() + timeout}
        with execution_lock(queue.root, filename=_BROKER_LOCK):
            with execution_lock(queue.root, filename=_DESKTOP_LOCK):
                _reject_outstanding(queue)
                if request_path is not None:
                    value["request_sha256"] = _stage(request_path, work)
                if monotonic() >= end or not queue.submit(task_id, value):
                    raise SandboxUnavailable("桌面验收未能发布本次请求")
            try:
                self.start()
                while monotonic() < end:
                    if (result := queue.result(task_id)) is not None:
                        return self._read_result(task_id, value, result, work, output)
                    sleep(.05)
                if request_path is not None:
                    self._observe_late_install_error(task_id, value, work, output, end)
                raise SandboxUnavailable("等待桌面验收超时")
            finally:
                with suppress(RuntimeError):
                    with execution_lock(queue.root, filename=_DESKTOP_LOCK):
                        if queue.task_path(task_id).is_file():
                            queue.cancel(task_id)

    def _observe_late_install_error(self, task_id, value, work, output, deadline):
        # The execution deadline stays unchanged. Only an owned job's failure
        # can be collected during teardown; no late measurement is published.
        queue = self.queue
        result = queue.result(task_id)
        if result is None and _matching_install_lease(queue, task_id, value):
            end = deadline + _INSTALL_ERROR_RESPONSE_GRACE
            while result is None and (remaining := end - monotonic()) > 0:
                sleep(min(.05, remaining))
                result = queue.result(task_id)
        if isinstance(result, dict) and "error" in result:
            self._read_result(task_id, value, result, work, output)

    def _read_result(self, task_id, value, result, work, output):
        if not isinstance(result, dict) or result.get("job_id") != task_id or result.get("kind") != value["kind"]:
            raise SandboxUnavailable("桌面验收回执与本次请求不一致")
        if "error" in result:
            raise SandboxUnavailable(f"桌面验收未完成：{redact_secrets(str(result['error']))[:1200]}")
        if value["kind"] == "ready":
            if set(result) == {"job_id", "kind"}:
                return None
            raise SandboxUnavailable("桌面准备回执含有未授权输出")
        guest, digest = result.get("guest_id"), result.get("measurement_sha256")
        if (set(result) != {"job_id", "kind", "guest_id", "measurement_sha256"}
                or not isinstance(guest, str) or not SAFE_ID.fullmatch(guest)
                or not isinstance(digest, str) or not _DIGEST.fullmatch(digest)):
            raise SandboxUnavailable("桌面验收回执缺少已销毁来宾或完整测量")
        request, formal, _, exe = _staged_request(work, value["request_sha256"])
        with TemporaryDirectory(dir=output.parent, prefix=".forchat-desktop-result-") as temporary:
            stage = Path(temporary)
            accepted = stage / "result"
            _publish(work / "result", stage, accepted, request, exe, formal)
            if _completed_digest(accepted) != digest or os.path.lexists(output):
                raise SandboxUnavailable("桌面测量内容变化或输出目录已被占用")
            _plain_directory(output.parent)
            accepted.rename(output)
        return guest


def run_desktop_once(queue_root, *, launch, ready) -> bool:
    """Execute at most one nonexpired job in the trusted interactive action."""
    queue = _queue(queue_root)
    with execution_lock(queue.root, filename=_DESKTOP_LOCK):
        if any((queue.root / "leases").glob("*.json")):
            raise SandboxUnavailable("存在尚未结清的桌面验收租约，保留原作业")
        while (leased := queue.lease(_AGENT)) is not None:
            task_id, value, token = leased
            result = {"job_id": task_id, "kind": value.get("kind")}
            installer = None
            safe_to_remove = True
            try:
                _payload(task_id, value)
                if queue.cancelled(task_id) or time() >= value["deadline"]:
                    queue.complete(task_id, _AGENT, token, {**result, "error": "请求取消或已过期"})
                    continue
                if value["kind"] == "ready":
                    ready()
                else:
                    work = queue.root / "work" / task_id
                    request, formal, filename, exe = _staged_request(work, value["request_sha256"])
                    installer = work / "input" / filename
                    if installer_digest(installer) != request["identity"]["installer_sha256"]:
                        raise ValueError("桌面验收暂存安装器发生变化")
                    safe_to_remove = False
                    guest = launch(work / "input" / "request.json", work / "result")
                    if not isinstance(guest, str) or not SAFE_ID.fullmatch(guest):
                        raise ValueError("桌面执行者未确认已销毁来宾")
                    safe_to_remove = True
                    result.update(guest_id=guest, measurement_sha256=_seal_result(work, request, exe, formal))
            except (OSError, TypeError, ValueError, RuntimeError, KeyError) as exc:
                result["error"] = redact_secrets(str(exc))[:1200]
            if not queue.complete(task_id, _AGENT, token, result):
                raise SandboxUnavailable("桌面验收租约已变化，未签发结果")
            if safe_to_remove and installer is not None:
                with suppress(OSError, ValueError):
                    if ordinary_project_file(installer.parent, Path(installer.name)) == installer:
                        installer.unlink()
            return True
    return False
