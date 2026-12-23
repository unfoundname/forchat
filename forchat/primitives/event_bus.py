"""In-process event-log wakeups for SSE without fixed polling latency."""
from __future__ import annotations

import threading
from pathlib import Path
from weakref import WeakValueDictionary

_LOCK = threading.Lock()
_CONDITIONS: WeakValueDictionary[str, threading.Condition] = WeakValueDictionary()


def _condition(root: Path) -> threading.Condition:
    key = str(root.resolve())
    with _LOCK:
        condition = _CONDITIONS.get(key)
        if condition is None:
            condition = threading.Condition()
            _CONDITIONS[key] = condition
        return condition


def publish(root: Path) -> None:
    key = str(root.resolve())
    with _LOCK:
        condition = _CONDITIONS.get(key)
    if condition is not None:
        with condition:
            condition.notify_all()


def wait(root: Path, timeout: float = 0.05) -> None:
    condition = _condition(root)
    with condition:
        condition.wait(timeout=max(0.0, timeout))
