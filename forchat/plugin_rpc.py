"""Multiplexed newline JSON. A service may call an injected dependency during activation."""
from __future__ import annotations

import json
import queue
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from uuid import uuid4


class Channel:
    def __init__(self, reader, writer, handler: Callable, *, on_exit=None, on_event=None):
        self.reader = reader
        self.writer = writer
        self.handler = handler
        self.on_exit = on_exit
        self.on_event = on_event
        self.closed = threading.Event()
        self._lock = threading.Lock()
        self._write = threading.Lock()
        self._pending: dict[str, queue.SimpleQueue[dict]] = {}
        self._jobs: dict[str, threading.Event] = {}

    def send(self, item):
        line = json.dumps(item, ensure_ascii=False, allow_nan=False) + "\n"
        with self._write:
            if self.closed.is_set():
                raise RuntimeError("插件连接已关闭")
            self.writer.write(line)
            self.writer.flush()

    def read(self):
        try:
            for line in self.reader:
                try:
                    item = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(item, dict):
                    continue
                kind = item.get("type")
                key = item.get("id")
                if kind == "event":
                    if self.on_event:
                        self.on_event(item)
                    continue
                if not isinstance(key, str):
                    continue
                if kind == "request":
                    with self._lock:
                        if key in self._jobs or len(self._jobs) >= 64:
                            self.send({"type": "end", "id": key, "error": "插件请求过多或编号重复"})
                            continue
                        self._jobs[key] = cancel = threading.Event()
                    # A stop hook can still call an injected dependency. Keep the reader free.
                    threading.Thread(target=self._serve, args=(item, cancel), daemon=True).start()
                elif kind == "cancel":
                    with self._lock:
                        if job := self._jobs.get(key):
                            job.set()
                elif kind in ("chunk", "end"):
                    with self._lock:
                        if target := self._pending.get(key):
                            target.put(item)
        except (OSError, ValueError):
            pass
        finally:
            self.close()
            if self.on_exit:
                self.on_exit()

    def close(self):
        with self._lock:
            if self.closed.is_set():
                return
            self.closed.set()
            for target in self._pending.values():
                target.put({"type": "end", "error": "插件连接中断"})
            for job in self._jobs.values():
                job.set()

    def _serve(self, item, cancel):
        key = item["id"]
        result = {"type": "end", "id": key}
        try:
            for value in self.handler(item, cancel):
                if cancel.is_set():
                    break
                self.send({"type": "chunk", "id": key, "value": value})
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"[:600]
        finally:
            with self._lock:
                self._jobs.pop(key, None)
            with suppress(OSError, ValueError, RuntimeError):
                self.send(result)

    def stream(self, method, data, *, timeout=30, cancel=None):
        key = uuid4().hex
        target: queue.SimpleQueue[dict] = queue.SimpleQueue()
        with self._lock:
            if self.closed.is_set():
                raise RuntimeError("插件已退出")
            self._pending[key] = target
        ended = False
        try:
            self.send({"type": "request", "method": method, "id": key, "data": data})
            deadline = time.monotonic() + timeout
            while True:
                if cancel is not None and (cancel() if callable(cancel) else cancel.is_set()):
                    raise InterruptedError("插件请求已取消")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("插件请求超时")
                try:
                    packet = target.get(timeout=min(remaining, .1) if cancel is not None else remaining)
                except queue.Empty:
                    continue
                if packet["type"] == "end":
                    ended = True
                    if packet.get("error"):
                        raise RuntimeError(str(packet["error"])[:600])
                    return
                yield packet.get("value")
        finally:
            with self._lock:
                self._pending.pop(key, None)
            if not ended and not self.closed.is_set():
                with suppress(OSError, ValueError, RuntimeError):
                    self.send({"type": "cancel", "id": key})


    def request(self, method, data, timeout=30):
        values = list(self.stream(method, data, timeout=timeout))
        if len(values) != 1:
            raise RuntimeError("插件请求缺少唯一回执")
        return values[0]
