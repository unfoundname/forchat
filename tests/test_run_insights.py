"""Real journal projection, including the lifecycle of a rotated, resumed run."""
import json
import sys
import threading
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from forchat import run_insights
from forchat.insight_projection import empty_projection, project_event, run_view
from forchat.pricing import Price, Pricing
from forchat.primitives.runtime_resources import record_round_usage
from forchat.primitives.store import EventLog, execution_lock
from forchat.primitives.types import Budget
from forchat.run_insights import RunInsights
from forchat.server_manager import RunManager


def index(directory):
    manager = SimpleNamespace(runs_root=directory,
        _iter_runs=lambda limit: [p for p in directory.iterdir() if not p.name.startswith(".")],
        scheduled_run_status=lambda name: None,
        run_observation=lambda root, status, finished: {"status": status})
    sessions = SimpleNamespace(list_projects=lambda: [{"id": "p", "name": "项目"}],
        list_sessions=lambda: [{"project_id": "p", "title": "会话", "run_ids": ["a"],
                                "briefs": [{"run_id": "a", "title": "真实目标"}]}])
    return RunInsights(manager, sessions)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows executor observation")
@pytest.mark.parametrize("previous_finish", [False, True])
def test_insights_observes_executor_changes_with_unchanged_journal(tmp_path, previous_finish):
    root = tmp_path / "external"
    root.mkdir()
    journal = root / "events.jsonl"
    status = "failed" if previous_finish else "interrupted"
    history = '{"type":"worker_started","worker_id":"a","ts":1}\n'
    if previous_finish:
        history += '{"type":"run_finished","ts":2,"status":"failed"}\n'
    journal.write_text(history, encoding="utf-8")
    manager = RunManager(tmp_path, tmp_path / "workflows", lambda: None)
    insights = RunInsights(manager, index(tmp_path).sessions)
    insights._scan()
    assert insights.statuses({"external"}) == {"external": status}
    with execution_lock(root):
        with patch("forchat.run_insights.appended_events", side_effect=AssertionError("journal reread")):
            insights._scan()
        assert insights.statuses({"external"}) == {"external": "external"}
        assert insights.snapshot()["runs"][0]["status"] == "external"
    insights._scan()
    assert insights.statuses({"external"}) == {"external": status}


def test_hourly_usage_across_resume_and_checkpoint_drift():
    state = empty_projection()
    stamp = datetime(2030, 1, 1, 15, 30, tzinfo=timezone.utc).timestamp()

    def event(kind, **data):
        project_event(state, {"worker_id": "w", "type": kind, "ts": stamp, **data})

    def usage(prompt, output, hit=0, miss=0, **data):
        event("worker_usage", round=1, prompt_tokens=prompt, completion_tokens=output,
              cache_hit_tokens=hit, cache_miss_tokens=miss, **data)

    event("worker_started")
    usage(100, 20, 70, 10)
    stamp += 3600
    event("worker_started")
    usage(96, 23, 70, 10)  # one counter drifted back, not a new budget
    event("worker_started")
    usage(10, 2, 3, 5)  # confirmed new budget for the first round after a restart
    event("worker_started")
    usage(200, 200, receipt=None)  # only a budget fallback, not a measured receipt
    usage(230, 205, model="m", receipt={"input": 30, "output": 5, "hit": 0, "miss": 0,
                                         "currency": "CNY", "cost": 0})
    usage(231, 206, model="usd", receipt={"input": 1, "output": 1, "currency": "USD", "cost": 0.2})
    event("tool_call", tool="read")
    event("tool_result", tool="read")
    event("run_finished", status="done", elapsed=1.5)
    view = run_view("a", state)
    first, paid, usd, old = view["buckets"]
    assert first == dict(hour="2030-01-01T23", model="未记录模型", hit=70, miss=10,
                         unknown=20, output=20, requests=1)
    assert old == dict(hour="2030-01-02T00", model="未记录模型", hit=3, miss=5,
                       unknown=2, output=5, requests=2)
    assert paid["costCny"] == 0 and paid["unknown"] == 30 and "costCny" not in usd
    assert view["toolDays"] == [{"date": "2030-01-01", "tools": {}}, {"date": "2030-01-02", "tools": {"read": 1}}]
    assert view["status"] == "done" and view["elapsed"] == 1.5
    assert run_view("a", empty_projection())["toolDays"] is None


def test_resume_index_after_append_partial_rotation_and_restart(tmp_path):
    root = tmp_path / "a"
    root.mkdir()
    journal = root / "events.jsonl"
    record = json.dumps({"type": "tool_call", "ts": 1, "tool": "read"}).encode() + b"\n"
    journal.write_bytes(record + record[:-3])
    insights = index(tmp_path)
    insights._scan()
    row = insights.snapshot()["runs"][0]
    assert row["project_name"] == "项目" and row["name"] == "真实目标"
    assert row["toolDays"][0]["tools"] == {"read": 1}
    with journal.open("ab") as handle:
        handle.write(record[-3:])
    insights._scan()
    journal.rename(root / "events.1.jsonl")
    journal.write_bytes(record)
    insights._scan()
    assert insights.snapshot()["runs"][0]["toolDays"][0]["tools"] == {"read": 3}
    again = index(tmp_path)
    with patch("forchat.run_insights.appended_events", side_effect=AssertionError("unchanged run reread")):
        again._scan()
        assert again.snapshot()["runs"][0]["toolDays"][0]["tools"] == {"read": 3}
    (root / "events.1.jsonl").unlink()
    again._scan()
    assert again.snapshot()["runs"][0]["toolDays"][0]["tools"] == {"read": 1}


def test_token_projection_retains_high_water_across_drift_and_late_deliveries(tmp_path):
    log = EventLog(tmp_path / "a")

    def usage(delivery, number, prompt, output, hit, miss):
        log.append("worker_usage", worker_id="w", delivery=delivery, round=number, ts=number + 100,
                   prompt_tokens=prompt, completion_tokens=output, cache_hit_tokens=hit, cache_miss_tokens=miss)

    try:
        log.append("worker_started", worker_id="w", delivery=1, ts=100)
        usage(1, 1, 100, 20, 70, 10)
        usage(1, 2, 96, 22, 68, 8)
        usage(1, 3, 105, 24, 74, 11)
        log.read()
        insights = index(tmp_path)
        insights._scan()
        bucket, = insights.snapshot()["runs"][0]["buckets"]
        assert (bucket["hit"], bucket["miss"], bucket["unknown"], bucket["output"]) == (74, 11, 20, 24)

        log.append("worker_started", worker_id="w", delivery=2, ts=105)
        usage(2, 1, 110, 26, 77, 14)
        usage(1, 4, 60, 10, 20, 3)
        log.append("worker_usage", worker_id="w", delivery=1, round=5, ts=106, model="charged",
                   receipt={"input": 3, "output": 1, "hit": 1, "miss": 0, "currency": "CNY", "cost": 0.2})
        usage(2, 2, 120, 30, 83, 16)
        log.read()
        reopened = index(tmp_path)
        reopened._scan()
        buckets = {row["model"]: row for row in reopened.snapshot()["runs"][0]["buckets"]}
        inferred = buckets["未记录模型"]
        assert sum(inferred[key] for key in ("hit", "miss", "unknown")) == 120
        assert inferred["output"] == 30 and inferred["requests"] == 5
        charged = buckets["charged"]
        assert charged["hit"] == 1 and charged["output"] == 1 and charged["costCny"] == 0.2
    finally:
        log.close()


def test_usage_checkpoint_stops_at_the_captured_byte_count(tmp_path, monkeypatch):
    root = tmp_path / "a"
    root.mkdir()
    journal = root / "events.jsonl"
    record = b'{"type":"tool_call","ts":1,"tool":"read"}\n'
    journal.write_bytes(record)
    insights = index(tmp_path)
    read = run_insights.appended_events
    grew = False

    def append_then_read(path, offsets, **options):
        nonlocal grew
        if not grew:
            grew = True
            with journal.open("ab") as handle:
                handle.write(record)
        yield from read(path, offsets, **options)

    monkeypatch.setattr(run_insights, "appended_events", append_then_read)
    insights._scan()
    assert grew
    assert insights.snapshot()["runs"][0]["toolDays"][0]["tools"] == {"read": 1}
    insights._scan()
    assert insights.snapshot()["runs"][0]["toolDays"][0]["tools"] == {"read": 2}


def test_previous_checkpoint_rebuilds_if_offsets_exceed_the_saved_file_size(tmp_path):
    root = tmp_path / "a"
    root.mkdir()
    record = {"type": "tool_call", "ts": 1, "tool": "read"}
    line = (json.dumps(record) + "\n").encode()
    (root / "events.jsonl").write_bytes(line)
    insights = index(tmp_path)
    insights._scan()

    cache_file = tmp_path / ".insights-cache-v2" / "a.json"
    saved = json.loads(cache_file.read_bytes())
    key, = saved["offsets"]
    saved["offsets"][key] += len(line)
    project_event(saved, record)
    cache_file.write_text(json.dumps(saved), encoding="utf-8")

    restarted = index(tmp_path)
    restarted._scan()
    assert restarted.snapshot()["runs"][0]["toolDays"][0]["tools"] == {"read": 1}


def test_cold_request_does_not_wait_or_start_multiple_scans(tmp_path):
    insights = index(tmp_path)
    started, release, done = threading.Event(), threading.Event(), threading.Event()

    def scan():
        started.set()
        assert release.wait(5)
        done.set()

    with patch.object(insights, "_scan", side_effect=scan) as once:
        assert insights.snapshot()["indexing"] and started.wait(2)
        assert insights.snapshot()["indexing"]
        assert once.call_count == 1
        release.set()
        assert done.wait(2)


def test_receipt_is_charged_from_provider_counters_in_recorded_currency():
    runtime = SimpleNamespace(model="m", pricing=Pricing({"m": Price(1, 100, currency="CNY")}),
                              _charge_total=Mock(), log=Mock())
    worker = SimpleNamespace(budget=Budget(), id="x", delivery=2, generation_seconds=0)
    record_round_usage(runtime, worker, 1, {"prompt": 10, "completion": 5, "cache_miss": 10,
                       "receipt": {"input": 10, "output": 0, "hit": 0, "miss": 0}})
    usage = runtime.log.append.call_args.kwargs
    assert usage["delivery"] == 2
    assert usage["receipt"] == {"input": 10, "output": 0, "hit": 0, "miss": 0, "currency": "CNY", "cost": 0.00001}
    assert usage["completion_tokens"] == 5  # existing budget semantics preserved
