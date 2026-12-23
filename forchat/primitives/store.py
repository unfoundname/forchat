"""EventLog：append-only 的不可变事件流，是"完整存储"的物理形态。

一条事件 = 一个 dict，落成 JSONL（一行一条）。查、重放、复盘都读它，不读对话历史。

四个工程约束：

1. **分段**：单文件超过 `FORCHAT_EVENT_LOG_MB`（默认 32）就滚动成 `events.<n>.jsonl`，
   长跑不会把内存和单文件一起撑爆；`read()` 按段顺序拼回来。
2. **耐久**：每条都 flush；`report` / `worker_done` / `run_finished` 这类关键事件额外 fsync，
   崩溃时丢的只是"正在写的那一行"，不会丢状态。
3. **线程安全**：并发 worker 同时 append 用锁串行化。
4. **跨进程安全**：append 时对 `events.lock` 加 OS 文件锁（Windows `msvcrt` / POSIX `flock`），
   两个进程写同一个 run 目录不会互相插行。
"""
from __future__ import annotations

import atexit
import hashlib
import os
import queue
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..atomic_file import write_atomic_bytes, write_atomic_text
from .event_bus import publish
from .jsonl import append_jsonl_record, decode_jsonl_record

# 这些事件出现后必须落盘（崩溃恢复依赖它们）
DURABLE_TYPES = {
    "report", "worker_done", "run_finished", "run_budget_exhausted", "run_resumed",
    "worker_created", "worker_launch_started", "worker_started", "worker_error", "tool_error",
    "worker_force_stopped", "worker_usage",
    "compact_summary_failed", "context_compacted", "compact_archive_failed",
    "delivery_record_verified", "task_claimed", "board_published", "background_started", "background_finished",
    "worker_followup_requested", "worker_followup_started", "worker_followup_cancelled",
    "user_steering_queued", "user_steering_cancelled", "worker_message_queued",
}
# 工具调用/结果的全文单独进 tools.jsonl，events.jsonl 只留摘要（避免大段输出灌进主事件流）
TOOL_EVENTS = {"tool_call", "tool_result"}
SYNC_EVERY = 50


def _segment_identity(stat: os.stat_result) -> str:
    return f"{stat.st_dev}:{stat.st_ino}"


def _segment_number(path: Path) -> int:
    number = path.name.split(".")[1]
    return int(number) if number.isdecimal() else 0


def journal_manifest(paths: list[Path]) -> dict[str, list[int]]:
    result = {}
    for path in paths:
        stat = path.stat()
        result[_segment_identity(stat)] = [stat.st_size, stat.st_mtime_ns]
    return result


def appended_events(
    path: Path, offsets: dict[str, int], *, expected: str | None = None,
    end: int | None = None, allow_unterminated: bool = False,
):
    """Read newly appended records, releasing the file before handing them to a consumer."""
    key = None
    while True:
        with path.open("rb") as handle:
            stat = os.fstat(handle.fileno())
            identity = _segment_identity(stat)
            if expected is not None and identity != expected:
                raise FileNotFoundError(path)
            if key is None:
                key = identity
                end = stat.st_size if end is None else min(end, stat.st_size)
                offset = offsets.get(key, 0)
                if offset > end:
                    offset = 0
            if end is None or identity != key or offset >= end:
                return
            handle.seek(offset)
            # Bound both the snapshot and the amount kept open at a time on Windows.
            lines = []
            remaining = end - offset
            while remaining and end - offset - remaining < 512 * 1024:
                line = handle.readline(remaining)
                if not line:
                    break
                lines.append(line)
                remaining -= len(line)
        if not lines:
            return
        for line in lines:
            if not line.endswith(b"\n") and not allow_unterminated:
                return
            offset += len(line)
            offsets[key] = offset
            event = decode_jsonl_record(line)
            if event is not None:
                yield event


def _lock_handle(handle: Any, blocking: bool = True) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))


def _unlock_handle(handle: Any) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def execution_lock(root: Path, *, filename: str = "execution.lock", blocking: bool = False):
    """Reserve a local executor directory until this process releases the OS lock."""
    with (root / filename).open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        try:
            _lock_handle(handle, blocking=blocking)
        except OSError as exc:
            raise RuntimeError("run already executing in another process") from exc
        try:
            yield
        finally:
            _unlock_handle(handle)


def execution_lock_held(root: Path) -> bool | None:
    """Observe the Windows executor lock without taking a lock or changing the file."""
    if sys.platform != "win32":
        return None  # POSIX flock does not block ordinary reads.
    try:
        handle = (root / "execution.lock").open("rb", buffering=0)
    except FileNotFoundError:
        return False
    except OSError:
        return None
    with handle:
        try:
            # The exclusive CRT byte-range lock denies reads through a second handle.
            handle.read(1)
        except PermissionError:
            return True
        except OSError:
            return None
    return False


class EventLog:
    def execution_lock(self):
        return execution_lock(self.root)

    def __init__(self, root: Path | str, max_mb: float | None = None) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "events.jsonl"
        size = max_mb if max_mb is not None else os.environ.get("FORCHAT_EVENT_LOG_MB", 32)
        self.max_bytes = max(4096, int(float(size) * 1024 * 1024))
        self._lock = threading.Lock()
        self._queue_lock = threading.Lock()
        self._since_sync = 0
        self._handles: dict[Path, Any] = {}
        self._lock_handle: Any = None
        self._lock_path = self.root / "events.lock"
        if not self.path.exists():
            self.path.touch()
        if not self._lock_path.exists():
            self._lock_path.touch()
        self._event_size = 0
        self._async = os.environ.get("FORCHAT_EVENT_ASYNC", "1") != "0"
        self._closed = False
        self._writer_error: Exception | None = None
        self._write_queue: queue.Queue[dict[str, Any] | None] | None = (
            queue.Queue(maxsize=10000) if self._async else None
        )
        self._last_fsync = time.monotonic()
        self._async_fsync_seconds = max(0.05, float(os.environ.get("FORCHAT_EVENT_ASYNC_FSYNC", "1.0")))
        self._writer: threading.Thread | None = None
        if self._write_queue is not None:
            self._writer = threading.Thread(target=self._writer_loop, args=(self._write_queue,),
                                            name="event-writer", daemon=True)
            self._writer.start()
            atexit.register(self._close)

    # ------------------------------------------------------------------ 写
    def append(self, type: str, **fields: Any) -> dict[str, Any]:
        event = {"type": type, "ts": time.time(), **fields}
        compact = event
        if type in TOOL_EVENTS:
            # 工具调用/结果全文进 tools.jsonl；events.jsonl 只留摘要，别把大段输出灌进去
            compact = dict(event)
            compact.pop("value", None)
            for key in ("arguments", "result", "text"):
                if key in compact:
                    compact[key] = str(compact[key])[:500]

        if self._write_queue is not None and type not in DURABLE_TYPES and type not in TOOL_EVENTS:
            with self._queue_lock:
                self._raise_write_failure()
                if not self._closed:
                    self._write_queue.put(compact)
                    return event
        self._flush_queue()

        with self._lock:
            # 跨进程文件锁：两个进程写同一个 run 目录时不会互相插行
            with self._lock_file():
                self._maybe_rotate()
                if type in TOOL_EVENTS:
                    self._maybe_rotate_tools()
                    self._write_line(self.root / "tools.jsonl", event, durable=True)
                self._write_line(self.path, compact, durable=type in DURABLE_TYPES)
            publish(self.root)
        return event

    def _writer_loop(self, pending: queue.Queue[dict[str, Any] | None]) -> None:
        while True:
            item = pending.get()
            if item is None:
                pending.task_done()
                return
            batch = [item]
            while True:
                try:
                    nxt = pending.get_nowait()
                except queue.Empty:
                    break
                if nxt is None:
                    pending.task_done()
                    continue
                batch.append(nxt)
            try:
                # Drain pending callers after a write failure without asserting their records landed.
                if self._writer_error is not None:
                    continue
                with self._lock:
                    with self._lock_file():
                        can_rotate = self._maybe_rotate()
                        for index, compact in enumerate(batch):
                            if can_rotate and self._event_size >= self.max_bytes:
                                can_rotate = self._maybe_rotate(refresh=False)
                            self._write_line(self.path, compact, inspect_tail=index == 0)
                        now = time.monotonic()
                        handle = self._handles.get(self.path)
                        if handle is not None and now - self._last_fsync >= self._async_fsync_seconds:
                            os.fsync(handle.fileno())
                            self._last_fsync = now
                    publish(self.root)
            except Exception as exc:
                self._writer_error = exc
            finally:
                for _ in batch:
                    pending.task_done()

    def _flush_queue(self) -> None:
        if self._write_queue is not None:
            self._write_queue.join()
        self._raise_write_failure()

    def _raise_write_failure(self) -> None:
        if self._writer_error is not None:
            raise OSError("background event log write failed") from self._writer_error

    def _maybe_rotate_tools(self) -> None:
        path = self.root / "tools.jsonl"
        self._rotate_stream(path, self._active_size(path))

    def _handle_for(self, path: Path) -> Any:
        handle = self._handles.get(path)
        if handle is None:
            handle = path.open("ab+")
            self._handles[path] = handle
        return handle

    def _close_handle(self, path: Path) -> None:
        handle = self._handles.pop(path, None)
        if handle is not None:
            handle.close()

    def _write_line(self, path: Path, event: dict[str, Any], durable: bool = False, *, inspect_tail: bool = True) -> None:
        handle = self._handle_for(path)
        size = append_jsonl_record(handle, event, inspect_tail=inspect_tail)
        if path == self.path:
            self._event_size += size
        self._since_sync += 1
        if durable or self._since_sync >= SYNC_EVERY:
            os.fsync(handle.fileno())
            self._since_sync = 0

    @contextmanager
    def _lock_file(self):
        if self._lock_handle is None:
            self._lock_handle = self._lock_path.open("a+b")
        _lock_handle(self._lock_handle)
        try:
            yield
        finally:
            try:
                # No writer can retain a handle to an active segment across rotation.
                for path in list(self._handles):
                    self._close_handle(path)
            finally:
                _unlock_handle(self._lock_handle)
                if self._closed:
                    self._close_lock_handle()

    def _close_lock_handle(self) -> None:
        if self._lock_handle is not None:
            self._lock_handle.close()
            self._lock_handle = None

    @staticmethod
    def segment_paths(root: Path, stream: str = "events") -> list[Path]:
        segs = sorted(root.glob(f"{stream}.*.jsonl"), key=_segment_number)
        path = root / f"{stream}.jsonl"
        if path.is_file():
            segs.append(path)
        return segs

    @classmethod
    def journal_snapshot(cls, root: Path, stream: str = "events") -> list[tuple[Path, str, list[int]]]:
        """Capture paths and identities in journal order, or retry discovery after rotation."""
        paths = cls.segment_paths(root, stream)
        try:
            files = journal_manifest(paths)
        except FileNotFoundError as exc:
            if paths == cls.segment_paths(root, stream):
                raise OSError("run journal segment listed but unavailable") from exc
            raise
        if paths != cls.segment_paths(root, stream):
            raise FileNotFoundError(root)
        if len(paths) != len(files):
            raise ValueError("journal segment paths share a file identity")
        return [(path, key, stamp) for path, (key, stamp) in zip(paths, files.items())]

    @staticmethod
    def _active_size(path: Path) -> int:
        try:
            return path.stat().st_size
        except FileNotFoundError:
            return 0

    def _maybe_rotate(self, *, refresh: bool = True) -> bool:
        size = self._active_size(self.path) if refresh else self._event_size
        self._event_size = self._rotate_stream(self.path, size)
        return self._event_size < self.max_bytes

    def _rotate_stream(self, path: Path, size: int) -> int:
        if size < self.max_bytes:
            return size
        self._close_handle(path)
        stream = path.stem
        index = max(map(_segment_number, self.root.glob(f"{stream}.*.jsonl")), default=0) + 1
        target = self.root / f"{stream}.{index}.jsonl"
        while target.exists():
            index += 1
            target = self.root / f"{stream}.{index}.jsonl"
        try:
            path.replace(target)
        except PermissionError:
            # A reader may deny rename while still allowing append on Windows.
            return size
        return 0

    def close(self) -> None:
        try:
            self._close()
        finally:
            if self._writer is not None and not self._writer.is_alive():
                atexit.unregister(self._close)

    def _close(self) -> None:
        # Finish admitting async writes before draining, then keep late writes synchronous.
        with self._queue_lock:
            if self._closed:
                return
            self._closed = True
            if self._write_queue is not None and self._writer is not None:
                self._write_queue.join()
                self._write_queue.put(None)
                self._writer.join()
            with self._lock:
                self._close_lock_handle()
            self._raise_write_failure()

    def artifact(self, name: str, content: str | bytes, *, preserve_versions: bool = False) -> str:
        """Publish an artifact, optionally preserving prior bytes for the same name."""
        safe = name.replace("/", "_").replace("\\", "_")
        folder = self.root / "artifacts"
        target = folder / safe
        with self._lock, self._lock_file():
            if not preserve_versions:
                if isinstance(content, bytes):
                    write_atomic_bytes(target, content)
                else:
                    write_atomic_text(target, content)
            else:
                if (folder.is_symlink() or not folder.resolve().is_relative_to(self.root.resolve())
                        or target.is_symlink()):
                    raise ValueError("附件路径越出运行目录")
                data = content if isinstance(content, bytes) else content.encode("utf-8")
                if target.exists():
                    if target.read_bytes() == data:
                        return target.relative_to(self.root).as_posix()
                    revision = hashlib.sha256(data).hexdigest()[:16]
                    target = folder / "versions" / revision / safe
                    if target.is_symlink() or not target.resolve().is_relative_to(folder.resolve()):
                        raise ValueError("附件版本路径越出附件目录")
                if target.exists():
                    if target.read_bytes() != data:
                        raise ValueError("附件版本路径已包含不同内容")
                else:
                    write_atomic_bytes(target, data)
        return target.relative_to(self.root).as_posix()

    # ------------------------------------------------------------------ 读
    def read(self) -> list[dict[str, Any]]:
        return list(self.iter_events())

    def iter_events(self, stream: str = "events"):
        """Stream either journal without loading large tool results into memory."""
        self._flush_queue()
        yield from self.iter_existing(self.root, stream, require_complete=True)

    @classmethod
    def iter_existing(cls, root: Path, stream: str = "events", *, require_complete: bool = False):
        """Read persisted records; recovery and acceptance surface inaccessible segments."""
        if stream not in ("events", "tools"):
            raise ValueError("unknown event stream")
        offsets: dict[str, int] = {}
        previous_sizes: dict[str, int] = {}
        failed_snapshot = None
        while True:
            segments = None
            try:
                segments = cls.journal_snapshot(root, stream)
                if require_complete:
                    sizes = {key: size for _, key, (size, _) in segments}
                    if any(sizes.get(key, -1) < size for key, size in previous_sizes.items()):
                        raise OSError("run journal segment disappeared or shrank during replay")
                    previous_sizes = sizes
                for path, key, (size, _) in segments:
                    if offsets.get(key) == size:
                        continue
                    try:
                        # Older journals can end with a complete JSON record and no newline.
                        yield from appended_events(path, offsets, expected=key, end=size, allow_unterminated=True)
                    except OSError as exc:
                        if require_complete or isinstance(exc, FileNotFoundError):
                            raise
                    if require_complete and offsets.get(key, 0) < size:
                        raise OSError(f"run journal segment was truncated while reading {path.name}")
                return
            except FileNotFoundError as exc:
                if segments is not None and segments == failed_snapshot:
                    raise OSError("run journal segment could not be opened") from exc
                failed_snapshot = segments

    def query(
        self,
        type: str | None = None,
        worker_id: str | None = None,
        since_ts: float | None = None,
    ) -> list[dict[str, Any]]:
        out = []
        for event in self.read():
            if type and event.get("type") != type:
                continue
            if worker_id and event.get("worker_id") != worker_id:
                continue
            if since_ts and event.get("ts", 0) < since_ts:
                continue
            out.append(event)
        return out

    def size_mb(self) -> float:
        while True:
            try:
                return sum(size for _, _, (size, _) in self.journal_snapshot(self.root)) / 1024 / 1024
            except FileNotFoundError:
                continue
