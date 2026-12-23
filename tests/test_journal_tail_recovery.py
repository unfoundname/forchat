"""A writer can continue each JSONL stream after its predecessor was interrupted."""
import pytest

from forchat.primitives.store import EventLog
from forchat.run_events import appended_events


@pytest.mark.parametrize("stream", ["events", "tools"])
@pytest.mark.parametrize("tail", [b'{"type":"broken"', b'{"type":"broken","text":"' + "断".encode("utf-8")[:2]])
def test_new_records_survive_a_torn_journal_tail(tmp_path, stream, tail):
    first = EventLog(tmp_path)
    started = first.append("run_started")
    called = first.append("tool_call", worker_id="w", tool="read", arguments={"path": "result.txt"})
    first.close()
    path = tmp_path / f"{stream}.jsonl"
    with path.open("ab") as interrupted:
        interrupted.write(tail)
    old_bytes = path.read_bytes()
    offsets = {}
    earlier = list(appended_events(path, offsets))
    assert len(earlier) == (2 if stream == "events" else 1)

    resumed = EventLog(tmp_path)
    try:
        if stream == "events":
            update = resumed.append("worker_status_updated", worker_id="w", action="已续跑")
            finish = resumed.append("run_finished", status="done")
            expected = [update, finish]
        else:
            result = resumed.append("tool_result", worker_id="w", tool="read", result="最终文件内容")
            expected = [result]
    finally:
        resumed.close()

    records = list(EventLog.iter_existing(tmp_path, stream))
    assert records == earlier + expected
    assert list(appended_events(path, offsets)) == expected
    assert path.read_bytes().startswith(old_bytes + b"\n")
    assert records[0]["type"] == (started if stream == "events" else called)["type"]
