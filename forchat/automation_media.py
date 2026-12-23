"""Media defaults for automated project checks. Interactive terminals keep their own environment."""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import Lock

from .check_evidence import file_fingerprints
from .secrets_runtime import redact_secrets

FAKE_DEVICE = "--use-fake-device-for-media-stream"
_WORKER: ContextVar[tuple[MediaAccess, dict] | None] = ContextVar("media_check_owner", default=None)
_LAUNCH: ContextVar[str | None] = ContextVar("forchat_automated_media", default=None)
_NODE_HELPER = Path(__file__).with_name("test_media.cjs")
_NATIVE = re.compile(
    r"(?i)\b(?:node|npm|pnpm|yarn|npx|electron|pwsh|powershell|py|python\d*|bun|deno)\b|[.](?:ps1|cmd|bat|exe)\b"
)


@contextmanager
def automated_launch(*, physical=False):
    token = _LAUNCH.set("physical" if physical else "synthetic")
    try:
        yield
    finally:
        _LAUNCH.reset(token)


def _preload():
    if not _NODE_HELPER.is_file():
        raise OSError("自动测试的合成输入支持文件丢失")
    return f'--require="{_NODE_HELPER.as_posix()}"'


def terminal_media(script):
    mode = _LAUNCH.get()
    if mode is None:
        return {}
    from .isolation import ProjectIsolation, current

    options = (
        mode == "synthetic"
        and not isinstance(current(), ProjectIsolation)
        and (isinstance(script, list) or _NATIVE.search(script))
    )
    return {"mediaMode": mode, "mediaOption": _preload() if options else None}


def prepare_automated_process(command, env):
    """Apply after inherited variables. Child environment does not grant device access."""
    mode = _LAUNCH.get()
    if mode is None:
        return command
    env["FORCHAT_TEST_MEDIA"] = mode
    if mode == "physical":
        return command
    if Path(str(command[0])).stem.casefold() in {"electron", "chrome", "chromium", "msedge"}:
        if env.get("ELECTRON_RUN_AS_NODE") != "1" and not any(
            str(a).split("=")[0] == FAKE_DEVICE for a in command
        ):
            command = [command[0], FAKE_DEVICE, *command[1:]]
    elif env.get("FORCHAT_SANDBOX_PROJECT") != "1":
        option = _preload()
        base = env.get("NODE_OPTIONS", "")
        if option not in base:
            env["NODE_OPTIONS"] = (option + " " + base).strip()
    return command


class MediaAccess:
    """A desktop operator can grant the next identical check. No grants are restored from disk."""

    def __init__(self, log):
        self._log = log
        self._lock = Lock()
        self._active = {}

    @contextmanager
    def worker(self, worker_id, delivery, scope):
        state = {"worker_id": worker_id, "delivery": delivery, "scope": scope, "checks": {}, "next": None}
        with self._lock:
            self._active[worker_id] = state
        token = _WORKER.set((self, state))
        try:
            yield
        finally:
            _WORKER.reset(token)
            with self._lock:
                if self._active.get(worker_id) is state:
                    self._active.pop(worker_id)

    def snapshot(self):
        with self._lock:
            return {
                wid: {
                    "delivery": s["delivery"],
                    "scope": s["scope"],
                    "next": s["next"],
                    "checks": [c.copy() for c in s["checks"].values()],
                }
                for wid, s in self._active.items()
                if s["checks"]
            }

    def set_next(self, worker_id, scope, check_id, allow):
        with self._lock:
            s = self._active.get(worker_id)
            if (
                type(allow) is not bool
                or not s
                or s["scope"] != scope
                or not any(c["id"] == check_id for c in s["checks"].values())
            ):
                raise ValueError("未找到本轮已登记的检查。")
            if not allow and s["next"] != check_id:
                raise ValueError("该授权已失效或已经使用。")
            self._log.append(
                "physical_media_grant_set",
                worker_id=worker_id,
                delivery=s["delivery"],
                scope_id=scope,
                check=check_id,
                allowed=allow,
            )
            s["next"] = check_id if allow else None

    def consume(self, s: dict, check_name, root, target, cwd, command):
        # Only project scripts can be opted in. A changed command gets a new identity.
        if not target.is_relative_to(root) or not cwd.is_relative_to(root):
            return False
        path = target.relative_to(root).as_posix()
        files = file_fingerprints(root, [path], max_bytes=4 * 1024 * 1024)
        if not files:
            return False
        key = json.dumps([check_name, path, cwd.relative_to(root).as_posix(), command], ensure_ascii=False)
        digest = hashlib.sha256((key + files[path]).encode("utf8", "replace")).hexdigest()
        with self._lock:
            if self._active.get(s["worker_id"]) is not s:
                return False
            prior = s["checks"].get(check_name)
            if prior and prior["id"] != digest and prior["id"] == s["next"]:
                s["next"] = None
            s["checks"][check_name] = {"name": redact_secrets(check_name), "script": path, "id": digest}
            if digest != s["next"]:
                return False
            s["next"] = None
            self._log.append(
                "physical_media_grant_used",
                worker_id=s["worker_id"],
                delivery=s["delivery"],
                scope_id=s["scope"],
                check=digest,
                script=path,
            )
            return True


@contextmanager
def synthetic_checks():
    """Unattended preflight is never the user's chosen formal check."""
    token = _WORKER.set(None)
    try:
        yield
    finally:
        _WORKER.reset(token)


def check_media(check_name, root, target, cwd, command):
    current = _WORKER.get()
    return bool(current and current[0].consume(current[1], check_name, root, target, cwd, command))
