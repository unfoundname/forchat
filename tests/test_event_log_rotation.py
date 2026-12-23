"""Append-only journal segments remain ordered across simultaneous writers."""
import json
import os
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import suppress
from pathlib import Path
from queue import Empty
from threading import Event, Thread

import pytest

from forchat.primitives.store import EventLog


@pytest.mark.parametrize("stream", ["events", "tools"])
@pytest.mark.parametrize(("first_size", "second_size"), [(100, 5000), (2500, 2500)])
def test_rotation_reads_shared_size_and_reopens_active_file(tmp_path, monkeypatch, stream, first_size, second_size):
    monkeypatch.setenv("FORCHAT_EVENT_ASYNC", "0")
    first = EventLog(tmp_path, max_mb=0.004)
    second = EventLog(tmp_path, max_mb=0.004)
    kind = "report" if stream == "events" else "tool_result"
    try:
        first.append(kind, number=1, result="a" * first_size)
        second.append(kind, number=2, result="b" * second_size)
        second.append(kind, number=3)
        first.append(kind, number=4)
        assert (tmp_path / f"{stream}.1.jsonl").is_file()
        assert [row["number"] for row in EventLog.iter_existing(tmp_path, stream)] == [1, 2, 3, 4]
    finally:
        first.close()
        second.close()


def test_reader_sharing_violation_defers_rotation_without_losing_append(tmp_path, monkeypatch):
    log = EventLog(tmp_path, max_mb=0.004)
    replace = Path.replace
    try:
        log.append("report", number=1, summary="a" * 5000)

        def denied(source, target):
            if source == log.path:
                raise PermissionError("reader has the active segment open")
            return replace(source, target)

        with monkeypatch.context() as blocked:
            blocked.setattr(Path, "replace", denied)
            log.append("report", number=2)
        assert [row["number"] for row in log.iter_events()] == [1, 2]
        assert not (tmp_path / "events.1.jsonl").exists()
        log.append("report", number=3)
        assert (tmp_path / "events.1.jsonl").is_file()
        assert [row["number"] for row in log.iter_events()] == [1, 2, 3]
    finally:
        log.close()


def test_async_writer_rotates_without_waiting_for_a_durable_event(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_EVENT_ASYNC", "1")
    log = EventLog(tmp_path, max_mb=0.004)
    try:
        log.append("thinking", number=1, text="a" * 5000)
        assert [row["number"] for row in log.iter_events()] == [1]
        log.append("thinking", number=2, text="b")
        assert [row["number"] for row in log.iter_events()] == [1, 2]
        assert (tmp_path / "events.1.jsonl").is_file()
    finally:
        log.close()


@pytest.mark.parametrize("stream", ["events", "tools"])
@pytest.mark.parametrize("require_complete", [False, True])
def test_historical_reader_keeps_the_rotated_segment(tmp_path, monkeypatch, stream, require_complete):
    log = EventLog(tmp_path, max_mb=0.004)
    kind = "report" if stream == "events" else "tool_result"
    log.append(kind, number=1, result="a" * 5000)
    active = tmp_path / f"{stream}.jsonl"
    open_file = Path.open
    rotated = False

    def rotate_on_read(path, mode="r", *args, **kwargs):
        nonlocal rotated
        if path == active and mode == "rb" and not rotated:
            rotated = True
            log.append(kind, number=2)
        return open_file(path, mode, *args, **kwargs)

    try:
        with monkeypatch.context() as reading:
            reading.setattr(Path, "open", rotate_on_read)
            events = list(EventLog.iter_existing(tmp_path, stream, require_complete=require_complete))
        assert rotated
        assert [event["number"] for event in events] == [1, 2]
    finally:
        log.close()


def test_historical_reader_resumes_by_offset_when_a_large_segment_rotates(tmp_path):
    log = EventLog(tmp_path, max_mb=0.6)
    try:
        log.append("report", number=1, summary="a" * (530 * 1024))
        log.append("report", number=2, summary="b" * (120 * 1024))
        events = EventLog.iter_existing(tmp_path)
        assert next(events)["number"] == 1
        log.append("run_finished", number=3)
        assert (tmp_path / "events.1.jsonl").is_file()
        assert [event["number"] for event in events] == [2, 3]
    finally:
        log.close()


@pytest.mark.parametrize("stream", ["events", "tools"])
def test_rotation_appends_after_the_highest_retained_segment(tmp_path, stream):
    kind = "report" if stream == "events" else "tool_result"
    for segment, number in [("0002", 1), ("0010", 2)]:
        record = {"type": kind, "number": number}
        (tmp_path / f"{stream}.{segment}.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
    log = EventLog(tmp_path, max_mb=0.004)
    try:
        log.append(kind, number=3, result="a" * 6000)
        log.append(kind, number=4)
        records = list(EventLog.iter_existing(tmp_path, stream))
        assert [event["number"] for event in records] == [1, 2, 3, 4]
        assert (tmp_path / f"{stream}.11.jsonl").is_file()
    finally:
        log.close()


def test_close_flushes_an_append_already_entering_the_queue(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_EVENT_ASYNC", "1")
    log = EventLog(tmp_path)
    entering, release, closing = Event(), Event(), Event()
    put = log._write_queue.put

    def hold_append(item, *args, **kwargs):
        if item is not None:
            entering.set()
            assert release.wait(5)
        return put(item, *args, **kwargs)

    def close():
        closing.set()
        log.close()

    monkeypatch.setattr(log._write_queue, "put", hold_append)
    with ThreadPoolExecutor(max_workers=2) as pool:
        appended = pool.submit(log.append, "thinking", text="写入末尾")
        try:
            assert entering.wait(5)
            closed = pool.submit(close)
            assert closing.wait(5)
            try:
                closed.result(timeout=0.3)
            except TimeoutError:
                pass
        finally:
            release.set()
        expected = appended.result(timeout=5)
        closed.result(timeout=5)
    assert list(EventLog.iter_existing(tmp_path)) == [expected]
    assert log._write_queue.unfinished_tasks == 0


@pytest.mark.parametrize("async_mode", ["0", "1"])
def test_late_tool_after_close_keeps_full_record_and_releases_handle(tmp_path, monkeypatch, async_mode):
    monkeypatch.setenv("FORCHAT_EVENT_ASYNC", async_mode)
    log = EventLog(tmp_path)
    log.append("run_finished", status="interrupted")
    log.close()
    result = {"data": "交付" * 500}
    late = log.append("tool_result", worker_id="leaf", tool="inspect", result=result)
    events = list(EventLog.iter_existing(tmp_path))
    assert [event["type"] for event in events] == ["run_finished", "tool_result"]
    assert list(EventLog.iter_existing(tmp_path, "tools")) == [late]
    assert log._lock_handle is None


def test_async_write_failure_unblocks_and_rejects_durable_reports(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_EVENT_ASYNC", "1")
    log = EventLog(tmp_path)
    started = log.append("worker_started", worker_id="leaf")
    writing, fail, done = Event(), Event(), Event()
    write_error = PermissionError("cannot write the journal")
    write = log._write_line
    result = []

    def fail_async(path, event, *args, **kwargs):
        if event["type"] == "thinking":
            writing.set()
            assert fail.wait(5)
            raise write_error
        return write(path, event, *args, **kwargs)

    def report():
        try:
            log.append("report", worker_id="leaf", report={"verdict": "PASS"})
        except OSError as exc:
            result.append(exc)
        finally:
            done.set()

    monkeypatch.setattr(log, "_write_line", fail_async)
    waiter = Thread(target=report, daemon=True)
    log.append("thinking", worker_id="leaf")
    assert writing.wait(5)
    log.append("worker_status_updated", worker_id="leaf", action="waiting")
    waiter.start()
    fail.set()
    try:
        assert done.wait(2), "durable append blocked behind a failed writer"
        error, = result
        assert error.__cause__ is write_error
        with pytest.raises(OSError, match="event log"):
            log.append("thinking", worker_id="leaf")
        with pytest.raises(OSError, match="event log"):
            log.close()
        assert not log._writer.is_alive()
        assert list(EventLog.iter_existing(tmp_path)) == [started]
    finally:
        if not done.is_set():
            # Let the pre-fix writer and its caller leave the test cleanly.
            with suppress(Empty):
                while True:
                    log._write_queue.get_nowait()
                    log._write_queue.task_done()
        waiter.join(5)
        with suppress(OSError):
            log.close()


def test_usage_receipt_propagates_a_failed_disk_sync(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_EVENT_ASYNC", "1")
    log = EventLog(tmp_path)
    sync_error = OSError("cannot sync the usage receipt")

    def fail_sync(fd):
        raise sync_error

    try:
        with monkeypatch.context() as disk:
            disk.setattr(os, "fsync", fail_sync)
            with pytest.raises(OSError) as raised:
                log.append("worker_usage", worker_id="leaf", prompt_tokens=10)
            assert raised.value is sync_error
    finally:
        log.close()
