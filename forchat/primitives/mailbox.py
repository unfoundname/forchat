"""In-process worker mailbox.

The data plane between workers should not go through HTTP or the event log.
This mailbox is a small, thread-safe handoff queue; durable event logs remain
the audit trail.
"""
from __future__ import annotations

import threading
from typing import Any
from weakref import WeakSet


class Mailbox:
    def __init__(self) -> None:
        self._items: list[dict[str, Any]] = []
        self._lock = threading.Condition()
        self._sequence = 0
        self._sources: WeakSet = WeakSet()

    def wake(self, _completed=None) -> None:
        with self._lock:
            self._sequence += 1
            self._lock.notify_all()

    def watch(self, future):
        """One subscription per delivery, also covering completion during registration."""
        with self._lock:
            if future in self._sources:
                return
            self._sources.add(future)
        future.add_done_callback(self.wake)

    def cursor(self):
        with self._lock:
            return self._sequence

    def wait(self, cursor, timeout):
        """Check the sequence from before examining predicates to avoid a lost notification."""
        with self._lock:
            return self._lock.wait_for(lambda: cursor != self._sequence, timeout=timeout)

    def put(self, item: dict[str, Any]) -> None:
        with self._lock:
            self._items.append(item)
            if item.get("kind") != "progress":
                self.wake()

    def drain(self) -> list[dict[str, Any]]:
        with self._lock:
            items, self._items = self._items, []
            return items

    def size(self, *, urgent_only=False) -> int:
        with self._lock:
            if urgent_only:
                return sum(item.get("kind") != "progress" for item in self._items)
            return len(self._items)
