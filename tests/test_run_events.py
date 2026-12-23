"""Verify live-event playback follows the newest execution phase."""
import json
import time
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import Request, urlopen

import pytest

from forchat import run_events
from forchat.primitives.store import EventLog
from forchat.providers import FakeProvider, tool_chunks
from forchat.run_events import follow_run_events
from forchat.run_scheduler import RunTicket
from forchat.server import _make_handler
from forchat.server_manager import RunManager


def test_history_before_resume_does_not_stop_a_new_phase(tmp_path):
    old = [{"type": "run_started", "ts": 1}, {"type": "run_finished", "ts": 2}]
    new = [
        {"type": "run_resumed", "ts": 3},
        {"type": "assistant_message", "ts": 4, "text": "最新回复"},
        {"type": "run_finished", "ts": 5},
    ]
    for file, events in (("events.1.jsonl", old), ("events.jsonl", new)):
        (tmp_path / file).write_text(
            "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events),
            encoding="utf-8",
        )
    assert list(follow_run_events(tmp_path, since=2, timeout=0.5)) == new


def test_rotation_between_segment_discovery_and_read_keeps_event_order(tmp_path, monkeypatch):
    active = tmp_path / "events.jsonl"
    earlier = [{"type": "run_started", "ts": 1}, {"type": "tool_call", "ts": 2, "tool": "read"}]
    last = {"type": "run_finished", "ts": 3}
    active.write_text("".join(json.dumps(event) + "\n" for event in earlier), encoding="utf-8")
    read_appended = run_events.appended_events
    rotated = False

    def rotate_before_read(path, offsets, **kwargs):
        nonlocal rotated
        if not rotated:
            rotated = True
            path.rename(tmp_path / "events.1.jsonl")
            active.write_text(json.dumps(last) + "\n", encoding="utf-8")
        yield from read_appended(path, offsets, **kwargs)

    monkeypatch.setattr(run_events, "appended_events", rotate_before_read)
    assert list(follow_run_events(tmp_path, timeout=1)) == [*earlier, last]


def test_sse_sequence_cursor_resumes_same_timestamp_after_rotation(tmp_path):
    run_dir = tmp_path / ".runs" / "sequence-run"
    run_dir.mkdir(parents=True)
    active = run_dir / "events.jsonl"
    records = [
        {"type": "worker_created", "ts": 10.0, "worker_id": "a"},
        {"type": "tool_call", "ts": 10.0, "worker_id": "a", "tool": "read"},
        {"type": "worker_done", "ts": 9.0, "worker_id": "a", "status": "done"},
        {"type": "run_finished", "ts": 11.0, "status": "done"},
    ]
    active.write_text("".join(json.dumps(event) + "\n" for event in records), encoding="utf-8")
    manager = RunManager(tmp_path / ".runs", tmp_path / "workflows", lambda: None)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/runs/sequence-run/events"

    def read(last_id=None):
        headers = {"Last-Event-ID": last_id} if last_id is not None else {}
        with urlopen(Request(url, headers=headers), timeout=10) as response:
            return response.read().decode("utf-8")

    try:
        initial = read()
        first_id = initial.splitlines()[0].removeprefix("id: ")
        assert first_id == "e1"
        active.rename(run_dir / "events.1.jsonl")
        resumed = read(first_id)
        assert [line for line in resumed.splitlines() if line.startswith("id: ")] == ["id: e2", "id: e3", "id: e4"]
        assert "tool_call" in resumed and "worker_done" in resumed and "worker_created" not in resumed
        assert read("e4") == "data: [DONE]\n\n"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("cancel", [False, True])
def test_sse_follows_scheduled_continuation_after_previous_finish(tmp_path, monkeypatch, cancel):
    package = tmp_path / "workflows" / "continuation"
    package.mkdir(parents=True)
    (package / "workflow.json").write_text(json.dumps({
        "name": "continuation", "entry": "root",
        "workers": {"root": {"role": "Continue the task and report.", "tools": ["report"]}},
    }), encoding="utf-8")

    def provider(verdict):
        return FakeProvider([tool_chunks([("report", {"verdict": verdict, "summary": verdict})])])

    manager = RunManager(tmp_path / ".runs", package.parent, lambda: provider("FAIL"))
    run = manager.start("continuation", "Complete the task")
    run_id = run["id"]
    deadline = time.monotonic() + 5
    while manager.scheduled_run_status(run_id) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert manager.status(run_id)["finished"]
    root = tmp_path / ".runs" / run_id
    previous = list(EventLog.iter_existing(root))
    assert previous[-1]["type"] == "run_finished"

    manager.provider_factory = lambda: provider("PASS")
    with monkeypatch.context() as held:
        held.setattr(manager, "_dispatch_runs", lambda: None)
        assert manager.resume(run_id) is True
    assert manager.pause(run_id) is True
    wait = run_events.wait
    visited = False

    def resolve_queue(directory, interval):
        nonlocal visited
        if not visited:
            visited = True
            assert manager.scheduled_run_status(run_id) == "paused"
            if cancel:
                assert manager.stop(run_id) == 1
            else:
                assert manager.resume(run_id) is True
        wait(directory, interval)

    monkeypatch.setattr(run_events, "wait", resolve_queue)
    handler = _make_handler(manager)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/runs/{run_id}/events"

    try:
        with urlopen(Request(url, headers={"Last-Event-ID": f"e{len(previous)}"}), timeout=8) as response:
            frames = response.read().decode("utf-8").splitlines()
        assert visited
        assert frames[-2] == "data: [DONE]"
        new = [json.loads(line[6:]) for line in frames if line.startswith("data: {")]
        phases = [event for event in new if event["type"] in ("run_resumed", "run_finished")]
        if cancel:
            assert phases == []
        else:
            resumed, finished = phases
            assert resumed["type"] == "run_resumed"
            assert finished["type"] == "run_finished" and finished["status"] == "done"
        assert list(EventLog.iter_existing(root)) == previous + new
    finally:
        manager.stop(run_id)
        server.shutdown()
        server.server_close()
        handler.stop_triggers()


@pytest.mark.parametrize("rotate", [False, True])
def test_confirmed_executor_stop_drains_records_written_after_scan(tmp_path, rotate):
    active = tmp_path / "events.jsonl"
    start = {"type": "run_started", "ts": 1}
    last = {"type": "report", "ts": 2, "text": "最后写入的报告"}
    active.write_text(json.dumps(start) + "\n", encoding="utf-8")
    stopped = False

    def executor_status(root):
        nonlocal stopped
        if not stopped:
            stopped = True
            if rotate:
                active.rename(root / "events.1.jsonl")
            with active.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(last) + "\n")
        return "interrupted"

    assert list(run_events._follow_records(tmp_path, executor_status=executor_status, timeout=1)) == [
        (1, start), (2, last),
    ]


@pytest.mark.parametrize("initial_status", ["interrupted", "paused", "unknown", "external"])
def test_sse_waits_for_confirmed_stop_and_closes_without_fabricating_events(tmp_path, monkeypatch, initial_status):
    run_id = "unfinished-run"
    run_dir = tmp_path / ".runs" / run_id
    run_dir.mkdir(parents=True)
    journal = run_dir / "events.jsonl"
    original = json.dumps({"type": "run_started", "ts": 1}) + "\n"
    journal.write_text(original, encoding="utf-8")
    manager = RunManager(run_dir.parent, tmp_path / "workflows", lambda: None)
    status = initial_status
    waits = 0
    if initial_status == "paused":
        manager._scheduler.add(RunTicket(run_id, "test", None, "", paused=True))
    monkeypatch.setattr("forchat.server_manager.detached_executor_status", lambda root: status)

    def stop_during_wait(root, interval):
        nonlocal status, waits
        waits += 1
        if initial_status == "paused":
            assert manager.stop(run_id) == 1
        else:
            status = "interrupted"

    monkeypatch.setattr(run_events, "wait", stop_during_wait)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/runs/{run_id}/events"

    try:
        with urlopen(url, timeout=5) as response:
            body = response.read().decode("utf-8")
        assert body == f"id: e1\ndata: {original}\ndata: [DONE]\n\n"
        assert waits == (0 if initial_status == "interrupted" else 1)
        with urlopen(Request(url, headers={"Last-Event-ID": "e1"}), timeout=5) as response:
            assert response.read() == b"data: [DONE]\n\n"
        assert journal.read_text(encoding="utf-8") == original
    finally:
        server.shutdown()
        server.server_close()
