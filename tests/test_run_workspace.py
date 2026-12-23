"""The map's cached timeline must agree with a fresh replay after resume or rotation."""
import json
import sys

import pytest

from forchat import run_workspace
from forchat.primitives.replay import Replay
from forchat.primitives.store import EventLog, execution_lock
from forchat.primitives.worker_events import project_worker_events
from forchat.cli_status import resolve_run
from forchat.cli_status import run_status
from forchat.run_scheduler import RunTicket
from forchat.run_history import worker_history
from forchat.run_worker_trace import worker_trace_index
from forchat.run_workspace import RunWorkspaceIndex
from forchat.server_manager import RunManager


def test_individual_worker_cache_matches_insights_after_append_and_replay(tmp_path):
    from forchat.insight_projection import empty_projection, project_event, run_view

    log = EventLog(tmp_path)
    try:
        for wid in ("a", "b", "c"):
            log.append("worker_created", worker_id=wid, template="test", ts=1)
            log.append("worker_started", worker_id=wid, delivery=1, ts=2)
        log.append("worker_usage", worker_id="a", ts=3, round=1, prompt_tokens=100, completion_tokens=10,
                   cache_hit_tokens=90, cache_miss_tokens=10)
        log.append("worker_usage", worker_id="b", ts=4, receipt={"input": 20, "output": 2, "hit": 0, "miss": 0})
        log.append("worker_usage", worker_id="c", ts=5, receipt=None, prompt_tokens=600, completion_tokens=50)
        log.read()
        index = RunWorkspaceIndex()
        initial = index.snapshot(tmp_path)
        first, second, unmetered = initial["nodes"]
        assert first["usage"] == {"hit": 90, "miss": 10, "unknown": 0, "output": 10, "requests": 1}
        assert second["usage"]["unknown"] == 20 and "usage" not in unmetered
        assert (first["tokens"], second["tokens"], unmetered["tokens"]) == (110, 22, 0)
        assert "tokens=132" in Replay(log).summary()

        log.append("worker_started", worker_id="a", ts=6, delivery=2)
        log.append("worker_usage", worker_id="a", ts=7, delivery=2, round=1, prompt_tokens=5,
                   completion_tokens=1, cache_hit_tokens=0, cache_miss_tokens=5)
        log.append("worker_usage", worker_id="a", ts=8, delivery=1,
                   receipt={"input": 15, "output": 2, "hit": 12, "miss": 0})
        log.read()
        updated = index.snapshot(tmp_path, initial["revision"])
        assert first["usage"]["requests"] == 1
        assert updated["nodes"][0]["usage"] == {"hit": 102, "miss": 15, "unknown": 3, "output": 13, "requests": 3}
        assert updated["nodes"][0]["tokens"] == 133
        assert "tokens=155" in Replay(log).summary()
        assert updated["nodes"] == RunWorkspaceIndex().snapshot(tmp_path)["nodes"]
        state = empty_projection()
        for event in log.read():
            project_event(state, event)
        aggregate, = run_view("run", state)["buckets"]
        for key in first["usage"]:
            assert sum(node.get("usage", {}).get(key, 0) for node in updated["nodes"]) == aggregate[key]
    finally:
        log.close()


def test_graph_receipt_history_and_incremental_resume(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    path = root / "events.jsonl"

    def append(*events):
        with path.open("a", encoding="utf-8") as out:
            for event in events:
                out.write(json.dumps(event) + "\n")

    append({"ts": 10, "type": "worker_created", "worker_id": "a", "template": "check"},
           {"ts": 11, "type": "worker_started", "worker_id": "a"},
           {"ts": 12, "type": "worker_done", "worker_id": "a", "status": "done"},
           {"ts": 13, "type": "worker_created", "worker_id": "b", "parent": "a",
            "template": "merge", "dispatch_preflight": {"check_receipt": {"worker_id": "a"}}},
           {"ts": 14, "type": "worker_started", "worker_id": "b"},
           {"ts": 15, "type": "thinking", "worker_id": "b", "text": "private transient text"},
           {"ts": 16, "type": "run_finished"})
    index = RunWorkspaceIndex()
    first = index.snapshot(root)
    assert first["finished"]
    assert "private transient text" not in json.dumps(first)
    assert [(p["receipt_from"], p["worker_id"]) for p in first["timeline"] if p.get("receipt_from")] == [("a", "b")]
    assert index.snapshot(root, first["revision"])["unchanged"]

    path.rename(root / "events.0001.jsonl")
    append({"ts": 21, "type": "run_resumed"},
           {"ts": 22, "type": "worker_followup_requested", "worker_id": "b", "delivery": 2, "message": "修复"},
           {"ts": 23, "type": "worker_started", "worker_id": "b", "delivery": 2},
           {"ts": 24, "type": "worker_done", "worker_id": "b", "delivery": 1, "status": "failed"})
    second = index.snapshot(root, first["revision"])
    assert not second["finished"]
    assert second["append_to"] == first["revision"]
    assert len(second["timeline"]) == 4
    assert second["timeline"][-1]["state"] == "running"
    assert index.snapshot(root)["timeline"] == first["timeline"] + second["timeline"]
    fresh = Replay.graph_view(project_worker_events(EventLog.iter_existing(root)))
    assert all({key: node[key] for key in expected} == expected
               for node, expected in zip(second["nodes"], fresh["nodes"], strict=True))
    assert first["timeline"][-1]["type"] == "run_finished"


def test_graph_applies_report_before_next_segment_when_rotation_races_poll(tmp_path, monkeypatch):
    log = EventLog(tmp_path, max_mb=0.004)
    index = RunWorkspaceIndex()
    try:
        log.append("worker_created", worker_id="review", template="review")
        log.append("worker_started", worker_id="review")
        before = index.snapshot(tmp_path)
        log.append("report", worker_id="review", report={"verdict": "PASS", "summary": "a" * 5000})
        read = run_workspace.appended_events
        rotated = False

        def rotate_then_read(path, offsets, **options):
            nonlocal rotated
            if not rotated:
                rotated = True
                log.append("worker_done", worker_id="review", status="done")
                log.append("run_finished", status="done")
            yield from read(path, offsets, **options)

        monkeypatch.setattr(run_workspace, "appended_events", rotate_then_read)
        after = index.snapshot(tmp_path, before["revision"])
        assert rotated
        assert after["append_to"] == before["revision"]
        expected = ["report", "worker_done", "run_finished"]
        assert [point["type"] for point in after["timeline"]] == expected
        assert after["timeline"][0]["verdict"] == "PASS"
        assert after["nodes"][0]["summary"] == "a" * 200
        assert index.snapshot(tmp_path, after["revision"])["unchanged"]
    finally:
        log.close()


def test_current_worker_telemetry_does_not_inherit_or_accept_older_delivery(tmp_path):
    manager = RunManager(tmp_path, tmp_path / "workflows", lambda: None)
    log = EventLog(tmp_path / "telemetry")
    try:
        log.append("worker_created", worker_id="a", template="lead")
        log.append("worker_started", worker_id="a", delivery=1)
        # Older journals had no delivery tag on model telemetry.
        log.append("worker_context", worker_id="a", chars=120, messages=2)
        log.append("worker_usage", worker_id="a", completion_tokens=50, generation_seconds=5)
        log.append("assistant_message", worker_id="a", text="Old answer")
        log.read()
        first = manager.graph("telemetry", timeline=True)
        assert first["nodes"][0]["context_tokens_est"] == 30
        assert manager.live("telemetry")["workers"][0]["output"] == "Old answer"

        log.append("worker_followup_requested", worker_id="a", delivery=2, message="Recheck")
        log.append("worker_started", worker_id="a", delivery=2)
        log.read()
        pending = manager.graph("telemetry", timeline=True, revision=first["revision"])
        assert "context_tokens_est" not in pending["nodes"][0] and "tps" not in pending["nodes"][0]
        worker = manager.live("telemetry")["workers"][0]
        assert worker["context"] is None and worker["tps"] == 0 and worker["output"] == ""

        log.append("worker_context", worker_id="a", delivery=2, chars=200, messages=4)
        log.append("worker_usage", worker_id="a", delivery=2, completion_tokens=75, generation_seconds=5)
        log.append("assistant_message", worker_id="a", delivery=2, text="New answer")
        log.append("worker_context", worker_id="a", delivery=1, chars=40, messages=1)
        log.append("worker_usage", worker_id="a", delivery=1, completion_tokens=10, generation_seconds=5)
        log.append("assistant_message", worker_id="a", delivery=1, text="Delayed old answer")
        log.read()
        node, = manager.graph("telemetry", timeline=True)["nodes"]
        assert node["context_tokens_est"] == 50 and node["tps"] == 15
        worker, = manager.live("telemetry")["workers"]
        assert worker["context"]["tokens_est"] == 50 and worker["tps"] == 15
        assert worker["output"] == "New answer"
    finally:
        log.close()


def test_detached_live_reconstructs_round_and_report_for_the_current_delivery(tmp_path):
    manager = RunManager(tmp_path, tmp_path / "workflows", lambda: None)
    log = EventLog(tmp_path / "external")
    try:
        log.append("worker_created", worker_id="a", template="lead")
        log.append("worker_started", worker_id="a", delivery=1)
        log.append("round_start", worker_id="a", round=41)
        log.append("report", worker_id="a", delivery=1, report={"verdict": "PASS", "summary": "First proof"})
        log.read()
        view, = manager.live("external")["workers"]
        assert view["round"] == 41 and view["report"]["summary"] == "First proof"

        log.append("worker_followup_requested", worker_id="a", delivery=2, message="Recheck")
        log.append("round_start", worker_id="a", round=42)
        log.read()
        view, = manager.live("external")["workers"]
        assert view["round"] == 0 and view["report"] is None

        log.append("worker_started", worker_id="a", delivery=2)
        log.append("worker_usage", worker_id="a", delivery=2, round=7, completion_tokens=20)
        log.append("round_start", worker_id="a", delivery=1, round=43)
        log.read()
        assert manager.live("external")["workers"][0]["round"] == 7
        log.append("worker_restarted", worker_id="a", delivery=2, task="Recheck with refreshed context")
        log.append("round_start", worker_id="a", delivery=2, round=1)
        log.append("report", worker_id="a", delivery=2, report={"verdict": "PASS", "summary": "Current proof"})
        log.read()
        view, = manager.live("external")["workers"]
        assert view["round"] == 1 and view["report"]["summary"] == "Current proof"
        log.append("run_resumed")
        log.read()
        assert manager.live("external")["workers"][0]["report"] is None
    finally:
        log.close()


@pytest.mark.parametrize("admitted", [False, True])
def test_followup_reservation_does_not_collect_delayed_legacy_evidence(tmp_path, admitted):
    manager = RunManager(tmp_path, tmp_path / "workflows", lambda: None)
    log = EventLog(tmp_path / "pending")
    try:
        log.append("worker_created", worker_id="a", template="lead")
        log.append("worker_started", worker_id="a", delivery=1)
        log.append("worker_followup_requested", worker_id="a", delivery=2, message="Recheck")
        if admitted:
            log.append("worker_followup_started", worker_id="a", delivery=2)
            log.append("worker_queued", worker_id="a", delivery=2)
        log.append("worker_context", worker_id="a", chars=800, messages=7)
        log.append("worker_usage", worker_id="a", completion_tokens=50, generation_seconds=5)
        log.append("assistant_message", worker_id="a", text="Earlier output")
        log.append("checks_result", worker_id="a", passed=True)
        log.read()
        graph = manager.graph("pending", timeline=True)
        node, = graph["nodes"]
        assert node["delivery"] == 2 and node["status"] == "queued"
        assert "context_tokens_est" not in node and "tps" not in node
        assert graph["delivery"]["checks"] == []
        worker, = manager.live("pending")["workers"]
        assert worker["context"] is None and worker["output"] == ""

        if not admitted:
            log.append("worker_followup_started", worker_id="a", delivery=2)
        log.append("worker_started", worker_id="a", delivery=2)
        log.append("checks_result", worker_id="a", passed=True)
        log.append("worker_context", worker_id="a", chars=240, messages=3)
        log.append("assistant_message", worker_id="a", text="Current output")
        log.read()
        graph = manager.graph("pending", timeline=True)
        assert graph["nodes"][0]["context_tokens_est"] == 60
        assert [(check["number"], check["status"]) for check in graph["delivery"]["checks"]] == [(2, "passed")]
        assert manager.live("pending")["workers"][0]["output"] == "Current output"
    finally:
        log.close()


def test_report_diagnostics_are_worker_events_with_expandable_details(tmp_path):
    path = tmp_path / "events.jsonl"
    start = {"ts": 10, "type": "worker_started", "worker_id": "a", "delivery": 2}
    path.write_text(json.dumps(start) + "\n", encoding="utf-8")
    index = RunWorkspaceIndex()
    before = index.snapshot(tmp_path)

    reason = "未声明的文件 " + "x" * 400 + "\n请核对交付路径。"
    with path.open("a", encoding="utf-8") as handle:
        for event in (
            {"ts": 11, "type": "report_rejected", "worker_id": "a", "reason": "artifact_reference",
             "error": reason, "arguments": "not part of the diagnostic"},
            {"ts": 12, "type": "report_rejected", "worker_id": "a", "reason": "checks"},
            {"ts": 13, "type": "worker_delivery_preserved", "worker_id": "a", "delivery": 2,
             "artifacts": ["one.txt", "two.txt"]},
            {"ts": 14, "type": "spawn_rejected", "worker_id": "a", "reason": "output_not_writable",
             "path": "notes/review.md", "detail": "这个模板只能通过 write_artifact 提交运行附件。"},
            {"ts": 15, "type": "checks_result", "worker_id": "a", "passed": False,
             "reason": "receipt_unavailable", "detail": "脚本通过但候选已变化。"},
            {"ts": 16, "type": "report_repair_requested", "worker_id": "a", "delivery": 2,
             "verdict": "FAIL", "summary": "登录失败", "reason": "重放登录操作"},
            {"ts": 17, "type": "report_repair_blocked", "worker_id": "a", "delivery": 2,
             "verdict": "PARTIAL", "reason": "设备离线", "resume_when": "测试设备重新上线"},
            {"ts": 18, "type": "worker_done", "worker_id": "a", "delivery": 2,
             "status": "failed", "reason": "stop", "reported": True},
        ):
            handle.write(json.dumps(event) + "\n")

    delta = index.snapshot(tmp_path, before["revision"])
    assert delta["append_to"] == before["revision"]
    rejected, legacy, preserved, dispatch, check, repair, blocked, done = delta["timeline"]
    assert (rejected["worker_id"], rejected["delivery"], rejected["detail"]) == ("a", 2, reason)
    assert legacy["detail"] == "需要当前候选的通过检查结果。"
    assert preserved["verdict"] == "PARTIAL" and "2 项产物" in preserved["detail"]
    assert dispatch["detail"] == "notes/review.md\n这个模板只能通过 write_artifact 提交运行附件。"
    assert (check["passed"], check["reason"], check["detail"]) == (False, "receipt_unavailable", "脚本通过但候选已变化。")
    assert repair["detail"] == "登录失败\n重放登录操作" and repair["state"] == "running"
    assert blocked["detail"] == "设备离线\n恢复条件：测试设备重新上线"
    assert (done["state"], done["detail"], done["reported"]) == ("failed", "stop", True)
    trace = worker_trace_index(tmp_path, "a").response(tmp_path, "a", None, None)
    assert next(e for e in trace["events"] if e["type"] == "worker_done")["reported"] is True
    assert not any(point["type"] == "report" for point in delta["timeline"])
    assert "not part of the diagnostic" not in json.dumps(delta)
    assert index.snapshot(tmp_path)["timeline"] == before["timeline"] + delta["timeline"]


def test_unstarted_tools_refresh_history_without_becoming_tool_calls(tmp_path):
    journal = tmp_path / "events.jsonl"
    initial = (
        {"ts": 10, "type": "worker_created", "worker_id": "a", "template": "lead"},
        {"ts": 11, "type": "worker_started", "worker_id": "a", "delivery": 2},
        {"ts": 12, "type": "tool_call", "worker_id": "a", "delivery": 2, "tool": "read"},
        {"ts": 13, "type": "tool_result", "worker_id": "a", "delivery": 2, "tool": "read"},
    )
    journal.write_text("".join(json.dumps(event) + "\n" for event in initial), encoding="utf-8")
    index = RunWorkspaceIndex()
    before = index.snapshot(tmp_path)
    skipped = [
        {"type": "tool_rejected", "ts": ts, "worker_id": "a", "delivery": 2,
         "tool": tool, "reason": reason, "tool_call_id": call_id}
        for ts, tool, reason, call_id in ((14, "write_file", "stopped", "call_2"),
                                         (15, "report", "budget_hard", "call_3"))
    ]
    unrelated = {**skipped[0], "ts": 16, "reason": "not_in_whitelist"}
    incomplete = {key: value for key, value in skipped[0].items() if key != "tool_call_id"}
    with journal.open("a", encoding="utf-8") as handle:
        for event in [*skipped, unrelated, incomplete]:
            handle.write(json.dumps(event) + "\n")

    delta = index.snapshot(tmp_path, before["revision"])
    assert delta["append_to"] == before["revision"]
    assert delta["timeline"] == [
        {**event, "state": "running",
         "detail": f"tool={event['tool']}\nreason={event['reason']}\ntool_call_id={event['tool_call_id']}"}
        for event in skipped
    ]
    worker, = delta["nodes"]
    # The worker's full trace includes all four rejections. Only verified skipped
    # calls belong on the structural timeline above.
    assert worker["history_revision"] == len(initial) + len(skipped) + 2
    assert "current_tool" not in worker
    assert [point["type"] for point in index.snapshot(tmp_path)["timeline"]].count("tool_call") == 1
    assert worker_history(tmp_path, "a", event_types={"tool_rejected"})[:2] == skipped


def test_current_tool_is_cleared_on_denial_and_crosses_no_delivery_boundary(tmp_path, monkeypatch):
    root = tmp_path / "run"
    root.mkdir()
    journal = root / "events.jsonl"
    index = RunWorkspaceIndex()
    manager = RunManager(tmp_path, tmp_path / "workflows", lambda: None)
    monkeypatch.setattr(manager, "_queued_state", lambda _run_id: "running")

    def append(*entries):
        with journal.open("a", encoding="utf-8") as handle:
            for timestamp, kind, fields in entries:
                handle.write(json.dumps({"ts": timestamp, "type": kind, "worker_id": "a", **fields}) + "\n")

    append((10, "worker_created", {"template": "lead"}),
           (11, "worker_started", {"delivery": 1}),
           (12, "tool_call", {"tool": "read", "arguments": {"path": "sample.txt"}}))
    before = index.snapshot(root)
    assert before["nodes"][0]["current_tool"] == "read"
    assert before["nodes"][0]["current_tool_started_at"] == 12
    assert "sample.txt" not in json.dumps(before)
    assert manager.live("run")["workers"][0]["current_tool"]["name"] == "read"

    append((13, "tool_denied", {"tool": "read"}))
    denied = index.snapshot(root, before["revision"])
    assert denied["append_to"] == before["revision"] and denied["timeline"] == []
    assert "current_tool" not in denied["nodes"][0]
    assert manager.live("run")["workers"][0]["current_tool"] is None

    append((14, "worker_followup_requested", {"delivery": 2}),
           (15, "worker_started", {"delivery": 2}),
           (16, "tool_call", {"delivery": 2, "tool": "wait_workers"}),
           (17, "tool_result", {"delivery": 1, "tool": "read"}))
    assert index.snapshot(root)["nodes"][0]["current_tool"] == "wait_workers"
    append((18, "run_finished", {"status": "failed"}))
    finished = index.snapshot(root)
    assert finished["finished"] and "current_tool" not in finished["nodes"][0]
    assert manager.live("run")["workers"][0]["waiting_tool"] is False


@pytest.mark.skipif(sys.platform != "win32", reason="Windows byte-range executor lock")
def test_graph_notices_executor_exit_without_new_journal_events(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    journal = root / "events.jsonl"
    events = (
        {"ts": 10, "type": "worker_created", "worker_id": "a", "template": "lead"},
        {"ts": 11, "type": "worker_started", "worker_id": "a"},
        {"ts": 12, "type": "tool_call", "worker_id": "a", "tool": "bash"},
    )
    original = "".join(json.dumps(event) + "\n" for event in events)
    journal.write_text(original, encoding="utf-8")
    manager = RunManager(tmp_path, tmp_path / "workflows", lambda: None)

    stopped = manager.graph("run", timeline=True)
    assert stopped["executor_status"] == "interrupted"
    paused_summary = manager.status("run")
    assert paused_summary["status"] == "interrupted" and not paused_summary["finished"]
    assert not (root / "execution.lock").exists()
    revision = stopped["revision"]
    with execution_lock(root):
        active = manager.graph("run", timeline=True, revision=revision)
        assert active["unchanged"] and active["executor_status"] == "external"
        current = manager.status("run")
        assert current["status"] == "external" and current["alive"] and not current["finished"]
        assert manager.live("run")["workers"][0]["waiting_tool"]

    after = manager.graph("run", timeline=True, revision=revision)
    assert after["unchanged"] and after["executor_status"] == "interrupted"
    worker, = manager.live("run")["workers"]
    assert worker["status"] == "interrupted" and worker["current_tool"] is None
    assert manager.list_runs()[0]["status"] == "interrupted"
    assert journal.read_text(encoding="utf-8") == original


@pytest.mark.skipif(sys.platform != "win32", reason="Windows byte-range executor lock")
@pytest.mark.skipif(sys.platform != "win32", reason="Windows byte-range executor lock")
def test_read_views_confirm_a_durable_stop_only_after_the_executor_exits(tmp_path):
    root = tmp_path / "run"
    manager = RunManager(tmp_path, tmp_path / "workflows", lambda: None)
    log = EventLog(root)
    try:
        log.append("worker_created", worker_id="lead", template="lead")
        log.append("worker_started", worker_id="lead", delivery=1)
        log.append("worker_created", worker_id="child", template="review", parent="lead")
        log.append("worker_started", worker_id="child", delivery=1)
        log.append("report", worker_id="child", delivery=1, report={"summary": "Report before shutdown"})
        log.append("worker_force_stopped", worker_id="child", delivery=1)
        log.read()
        with execution_lock(root):
            active = manager.graph("run", timeline=True)
            assert active["executor_status"] == "external"
            assert next(node for node in active["nodes"] if node["id"] == "child")["status"] == "running"
            assert run_status(root)["worker_status"]["child"] == "running"

        stopped = manager.graph("run", timeline=True, revision=active["revision"])
        assert stopped["executor_status"] == "interrupted" and not stopped.get("unchanged")
        child = next(node for node in stopped["nodes"] if node["id"] == "child")
        assert child["status"] == "killed" and child["summary"] == ""
        assert manager.graph("run", timeline=True, revision=stopped["revision"])["unchanged"]
        assert manager.graph("run", timeline=True, revision=active["revision"])["nodes"] == stopped["nodes"]
        assert next(node for node in manager.graph("run")["nodes"] if node["id"] == "child")["status"] == "killed"
        workers = {worker["id"]: worker for worker in manager.live("run")["workers"]}
        assert workers["child"]["status"] == "killed" and workers["child"]["report"] is None
        assert workers["lead"]["status"] == "interrupted"
        assert run_status(root)["worker_status"] == {"lead": "interrupted", "child": "killed"}
    finally:
        log.close()


def test_status_and_graph_keep_previous_finish_provisional_during_continuation(tmp_path, monkeypatch):
    root = tmp_path / "continued"
    root.mkdir()
    journal = root / "events.jsonl"
    original = '{"type":"run_finished","ts":1,"status":"failed","total_tokens":40}\n'
    journal.write_text(original, encoding="utf-8")
    manager = RunManager(tmp_path, tmp_path / "workflows", lambda: None)

    with execution_lock(root):
        initial = manager.status(root.name)
        assert (initial["status"], initial["alive"], initial["finished"]) == ("external", True, False)
        graph = manager.graph(root.name, timeline=True)
        assert not graph["finished"] and graph["executor_status"] == "external"
        assert manager.live(root.name)["run"]["executor_status"] == "external"

    with monkeypatch.context() as cached:
        cached.setattr("forchat.server_manager.audit_summary", lambda *_: pytest.fail("journal summary recomputed"))
        restored = manager.status(root.name)
        assert (restored["status"], restored["alive"], restored["finished"], restored["tokens"]) == ("failed", False, True, 40)
        same = manager.graph(root.name, timeline=True, revision=graph["revision"])
        assert same["unchanged"] and same["finished"] and same["executor_status"] == "finished"
        with execution_lock(root):
            assert manager.list_runs()[0]["status"] == "external"
            same = manager.graph(root.name, timeline=True, revision=graph["revision"])
            assert same["unchanged"] and not same["finished"] and same["executor_status"] == "external"

    with journal.open("a", encoding="utf-8") as stream:
        stream.write('{"type":"run_resumed","ts":2}\n{"type":"run_finished","ts":3,"status":"done"}\n')
    assert manager.status(root.name)["status"] == "done"
    assert manager.graph(root.name, timeline=True)["finished"]


def test_run_discovery_keeps_rotated_history_and_scheduled_runs(tmp_path):
    for name in ("empty", ".insights-cache-v2", "rotated", "prepared", "scratch"):
        (tmp_path / name).mkdir()
    (tmp_path / "empty" / "events.jsonl").touch()
    completed = json.dumps({"type": "run_finished", "ts": 14, "status": "done"}) + "\n"
    (tmp_path / ".insights-cache-v2" / "events.jsonl").write_text(completed, encoding="utf-8")
    (tmp_path / "rotated" / "events.1.jsonl").write_text("42\n" + completed, encoding="utf-8")
    (tmp_path / "scratch" / "events.jsonl").write_text(
        json.dumps({"type": "workspace_created", "ts": 11}) + "\n", encoding="utf-8",
    )
    manager = RunManager(tmp_path, tmp_path / "workflows", lambda: None)
    manager._scheduler.add(RunTicket("prepared", "minimal", None, "Queued"))

    assert {item["id"]: item["status"] for item in manager.list_runs()} == {"rotated": "done", "prepared": "queued"}
    assert manager.graph("rotated", timeline=True)["finished"]
    assert manager.status("empty") is None and manager.live("scratch") is None
    assert resolve_run("rotated", tmp_path) == tmp_path / "rotated"
    assert resolve_run("empty", tmp_path) is None
    assert not (tmp_path / "rotated" / "events.jsonl").exists()
