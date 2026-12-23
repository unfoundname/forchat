"""Serialize only the file access, independently of longer project operations."""
import json
import os
from collections import defaultdict
from pathlib import Path
from threading import Lock
from time import sleep

from .atomic_file import write_atomic_text
from .primitives.store import execution_lock

# Queue local HTTP readers in memory. The Windows file lock otherwise retries
# in whole seconds even if a competing request releases it almost immediately.
_LOCAL_LOCKS = defaultdict(Lock)


def _access(path, operation):
    # The same lock protects short reads and atomic replacements across service instances.
    # A non-cooperating Windows reader can still briefly deny access.
    delays = iter((0.01, 0.03, 0.06))
    while True:
        try:
            with _LOCAL_LOCKS[path.parent], execution_lock(path.parent, filename="state.lock", blocking=True):
                return operation()
        except PermissionError as exc:
            code = getattr(exc, "winerror", None)
            if code not in (5, 32, 33) and not (os.name == "nt" and code is None and exc.errno == 13):
                raise
            delay = next(delays, None)
            if delay is None:
                raise
            sleep(delay)


def read_project_state(path: Path) -> dict | None:
    try:
        content = _access(path, lambda: path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return json.loads(content)


def write_project_state(path: Path, state: dict) -> None:
    content = json.dumps(state, ensure_ascii=False, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    _access(path, lambda: write_atomic_text(path, content))
