"""Project acceptance must wait for a temporarily unreadable journal segment."""
import json
import time
from pathlib import Path

import pytest

from forchat.primitives.store import EventLog
from forchat.project_tasks import ProjectTasks
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.run_report import write_run_report
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore


@pytest.mark.parametrize("change", ["vanished", "truncated"])
def test_authoritative_replay_rejects_a_segment_changed_after_discovery(tmp_path, monkeypatch, change):
    archived = tmp_path / "events.1.jsonl"
    hidden = tmp_path / "temporarily-offline.jsonl"
    record = b'{"type":"review_inputs_changed","number":1}\n'
    archived.write_bytes(record)
    (tmp_path / "events.jsonl").write_bytes(b'{"type":"run_finished","number":2}\n')
    open_file = Path.open
    modified = False

    def change_before_open(path, mode="r", *args, **kwargs):
        nonlocal modified
        if path == archived and mode == "rb" and not modified:
            modified = True
            if change == "vanished":
                archived.rename(hidden)
            else:
                archived.write_bytes(b"")
        return open_file(path, mode, *args, **kwargs)

    with monkeypatch.context() as concurrent:
        concurrent.setattr(Path, "open", change_before_open)
        with pytest.raises(OSError, match="journal segment"):
            list(EventLog.iter_existing(tmp_path, require_complete=True))
    assert modified
    if change == "vanished":
        hidden.rename(archived)
    else:
        archived.write_bytes(record)
    assert [row["number"] for row in EventLog.iter_existing(tmp_path, require_complete=True)] == [1, 2]


@pytest.mark.parametrize("operation", ["stat", "open"])
def test_an_unavailable_segment_with_a_stable_name_does_not_retry_forever(tmp_path, monkeypatch, operation):
    archived = tmp_path / "events.1.jsonl"
    archived.write_text('{"type":"report"}\n', encoding="utf-8")
    original = getattr(Path, operation)
    attempts = 0

    def missing(path, *args, **kwargs):
        nonlocal attempts
        if path == archived:
            attempts += 1
            assert attempts < 5, "journal discovery retried an unchanged unavailable segment"
            raise FileNotFoundError(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, operation, missing)
    with pytest.raises(OSError, match="journal segment"):
        list(EventLog.iter_existing(tmp_path, require_complete=True))


def test_project_archive_waits_for_the_complete_journal_even_with_a_cached_view(tmp_path, monkeypatch):
    package = tmp_path / "project-maintenance"
    package.mkdir()
    (package / "workflow.json").write_text(json.dumps({
        "name": package.name, "entry": "lead", "limits": {"shared_workspace": True},
        "workers": {
            "lead": {"role": "Coordinate.", "tools": ["spawn", "report"],
                     "can_spawn": ["review"], "required_review": "review"},
            "review": {"role": "Independently review.", "tools": ["report"]},
        },
    }), encoding="utf-8")
    source = tmp_path / "project"
    source.mkdir()
    (source / "reading.txt").write_text("approved text", encoding="utf-8")
    passed = tool_chunks([("report", {"verdict": "PASS", "summary": "Complete."})])
    responder = TemplateResponder({
        "lead": [tool_chunks([("spawn", {"template": "review", "task": "Review.", "wait": True})]), passed],
        "review": [passed],
    })
    manager = RunManager(tmp_path / "runs", tmp_path, lambda: FakeProvider(responder))
    session_store = SessionStore(tmp_path / "sessions")
    project_id = session_store.create_project("演示项目")["id"]
    tasks = ProjectTasks(manager, session_store)
    tasks.bind(project_id, str(source))
    with monkeypatch.context() as stopped_at_archive:
        stopped_at_archive.setattr(tasks, "_finish", lambda *_: None)
        run = tasks.submit(project_id, "Read and independently verify.")
        deadline = time.monotonic() + 8
        while manager.scheduled_run_status(run["id"]) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert manager.status(run["id"])["status"] == "done"

    directory = Path(run["run_dir"])
    current = directory / "events.jsonl"
    events = current.read_bytes().splitlines(keepends=True)
    # Keep completion and all other acceptance evidence readable.
    mid = next(i for i, line in enumerate(events)
               if 0 < i < len(events) - 1 and json.loads(line)["type"] == "worker_context")
    (directory / "events.1.jsonl").write_bytes(b"".join(events[:mid]))
    blocked = directory / "events.2.jsonl"
    blocked.write_bytes(events[mid])
    current.write_bytes(b"".join(events[mid + 1:]))
    assert manager.graph(run["id"], timeline=True)["finished"]
    report = directory / "report.md"
    previous_report = report.read_bytes()
    open_file = Path.open
    clock = [100.0]
    monkeypatch.setattr("forchat.project_tasks.monotonic", lambda: clock[0])

    def unavailable(path, mode="r", *args, **kwargs):
        if path == blocked and mode == "rb":
            raise PermissionError("temporarily inaccessible journal segment")
        return open_file(path, mode, *args, **kwargs)

    with monkeypatch.context() as access:
        access.setattr(Path, "open", unavailable)
        binding = tasks.binding(project_id)
        assert binding["active_run_id"] == run["id"]
        assert binding["accepted_run_id"] is None
        assert not (directory / "project-version.json").exists()
        with pytest.raises(PermissionError):
            write_run_report(directory)
        assert report.read_bytes() == previous_report
        log = EventLog(directory)
        try:
            with pytest.raises(PermissionError):
                log.read()
        finally:
            log.close()

    clock[0] += 6
    assert tasks.binding(project_id)["accepted_run_id"] == run["id"]
    version, = tasks.versions(project_id)
    assert version["run_id"] == run["id"] and version["number"] == 1
