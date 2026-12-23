"""Current delivery views never reuse an earlier delivery's completed report."""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run

from forchat.primitives import EventLog, Replay, Runtime, WorkflowDef
from forchat.primitives.worker_events import WorkerEventView, project_worker_events
from forchat.providers import FakeProvider, tool_chunks
from forchat.run_report import write_run_report
from forchat.server_manager import RunManager


def _history(directory: Path) -> EventLog:
    log = EventLog(directory)
    log.append("worker_created", worker_id="n001-manager", template="manager", parent=None, depth=0, ts=1)
    log.append("worker_started", worker_id="n001-manager", template="manager", delivery=1, ts=2)
    log.append("worker_created", worker_id="n002-child", template="child", parent="n001-manager", depth=1, ts=3)
    log.append("worker_started", worker_id="n002-child", template="child", delivery=1, ts=4)
    _complete(log, "OLD PASS", delivery=1, ts=5)
    return log


def _complete(log: EventLog, summary: str, delivery: int, ts: float, verdict: str = "PASS") -> None:
    status = "done" if verdict == "PASS" else "failed"
    budget = {"tokens": [40 * delivery, 1000], "seconds": [2 * delivery, 60]}
    log.append("worker_done", worker_id="n002-child", status=status, delivery=delivery,
               budget=budget, ts=ts)
    log.append("report", worker_id="n002-child", delivery=delivery, ts=ts + 0.1,
               report={"worker_id": "n002-child", "summary": summary, "verdict": verdict,
                       "status": status, "budget": budget})


def test_replay_hides_previous_report_when_followup_is_requested() -> None:
    with TemporaryDirectory(prefix="forchat-delivery-view-") as temporary:
        log = _history(Path(temporary))
        try:
            log.append("worker_followup_requested", worker_id="n002-child", delivery=2,
                       sender="n001-manager", message="Repair the result", ts=10)
            # The previous execution may still be finishing when its next delivery is accepted.
            _complete(log, "LATE OLD PASS", delivery=1, ts=11)
            replay = Replay(log)
            child = next(row for row in replay.graph()["nodes"] if row["id"] == "n002-child")
            assert child["status"] == "queued" and child["summary"] == ""
            assert "OLD PASS" not in replay.summary()
            assert "queued=1" in replay.summary()
            assert "OLD PASS" in replay.review(), "history must remain available"
        finally:
            log.close()


def test_interrupted_followup_report_does_not_reuse_success_or_negative_duration() -> None:
    with TemporaryDirectory(prefix="forchat-delivery-report-") as temporary:
        directory = Path(temporary)
        log = _history(directory)
        try:
            log.append("worker_followup_requested", worker_id="n002-child", delivery=2,
                       sender="n001-manager", message="Repair", ts=10)
            log.append("worker_followup_started", worker_id="n002-child", delivery=2, ts=11)
            log.append("worker_started", worker_id="n002-child", template="child", delivery=2, ts=20)
            log.append("run_finished", status="failed", workers=2, elapsed=21, ts=22)
            report = write_run_report(directory).read_text(encoding="utf-8")
            assert "OLD PASS" not in report and "- verdict: `PASS`" not in report
            assert "| n002-child | child | interrupted | 2.0 |" in report
            child = next(row for row in Replay(log).graph()["nodes"] if row["id"] == "n002-child")
            assert child["status"] == "interrupted" and child["summary"] == ""
        finally:
            log.close()


def test_run_report_measures_short_overlap_from_all_deliveries() -> None:
    with TemporaryDirectory(prefix="forchat-delivery-concurrency-") as temporary:
        directory = Path(temporary)
        log = EventLog(directory)
        try:
            log.append("worker_created", worker_id="root", template="lead", parent=None, ts=1)
            log.append("worker_started", worker_id="root", delivery=1, ts=1)
            log.append("worker_created", worker_id="build", template="build", parent="root", ts=20)
            log.append("worker_started", worker_id="build", delivery=1, ts=20)
            log.append("worker_created", worker_id="test", template="test", parent="root", ts=20.1)
            log.append("worker_started", worker_id="test", delivery=1, ts=20.1)
            log.append("worker_done", worker_id="test", delivery=1, status="done", ts=20.2)
            log.append("worker_done", worker_id="build", delivery=1, status="done", ts=20.3)
            log.append("worker_followup_requested", worker_id="build", delivery=2, ts=50)
            log.append("worker_followup_started", worker_id="build", delivery=2, ts=77)
            log.append("worker_started", worker_id="build", delivery=2, ts=80)
            log.append("worker_done", worker_id="build", delivery=1, status="failed", ts=85)
            log.append("worker_done", worker_id="build", delivery=2, status="done", ts=90)
            log.append("run_finished", status="done", workers=3, elapsed=119, ts=120)

            report = write_run_report(directory).read_text(encoding="utf-8")
            assert "peak-concurrency: `3` (includes root); median: `1`" in report
            assert "tail-20%: `1.0`; second-half-≤2: `100.0%`" in report
            assert "| build | build | done | 10.0 |" in report
        finally:
            log.close()


def test_run_report_shows_first_actual_starts_and_root_waits() -> None:
    with TemporaryDirectory(prefix="forchat-delivery-milestones-") as temporary:
        directory = Path(temporary)
        log = _history(directory)
        try:
            log.append("worker_created", worker_id="nested", template="verify", parent="n002-child", ts=6)
            log.append("worker_started", worker_id="nested", delivery=1, ts=7)
            log.append("tool_call", worker_id="nested", tool="wait_workers", ts=8)
            log.append("tool_call", worker_id="n001-manager", tool="wait_workers", ts=9)
            log.append("tool_result", worker_id="nested", tool="wait_workers", ts=10)
            log.append("tool_result", worker_id="n001-manager", tool="wait_workers", ts=14)
            log.append("worker_created", worker_id="review", template="verify", parent="n001-manager", ts=15)
            log.append("worker_queued", worker_id="review", ts=16)
            log.append("worker_started", worker_id="review", delivery=1, ts=20)
            log.append("worker_done", worker_id="review", delivery=1, status="done", ts=21)
            log.append("worker_followup_requested", worker_id="review", delivery=2, ts=22)
            log.append("worker_started", worker_id="review", delivery=2, ts=25)
            log.append("run_finished", status="done", workers=4, elapsed=30, ts=32)

            report = write_run_report(directory).read_text(encoding="utf-8")
            assert "first-child-start: `+2.0s` (`n002-child`)" in report
            assert "first-required-review-start" not in report
            assert "root wait_workers: `5.0s` across 1 returned calls" in report

            (directory / "workflow.json").write_text(json.dumps({
                "entry": "manager", "workers": {"manager": {"required_review": "verify"}},
            }), encoding="utf-8")
            report = write_run_report(directory).read_text(encoding="utf-8")
            assert "first-required-review-start: `+18.0s` (`review`)" in report
        finally:
            log.close()


def test_resume_excludes_unobserved_downtime_from_worker_durations_and_concurrency(tmp_path):
    log = EventLog(tmp_path)
    try:
        log.append("worker_created", worker_id="root", template="lead", ts=1)
        log.append("worker_started", worker_id="root", ts=1)
        log.append("worker_created", worker_id="review", parent="root", template="review", ts=2)
        log.append("worker_started", worker_id="review", ts=2)
        log.append("thinking", worker_id="review", ts=3, text="Last recorded activity before exit")
        log.append("user_steering_queued", worker_id="root", ts=99, input_seq=1, kind="resume",
                   sender="host", text="Continue with the same requirements")
        log.append("run_resumed", ts=100)
        waiting = project_worker_events(log.iter_events())
        assert {row["status"] for row in waiting.workers.values()} == {"interrupted"}

        log.append("worker_started", worker_id="root", ts=101)
        log.append("worker_done", worker_id="root", status="done", ts=110)
        log.append("run_finished", status="done", ts=110, elapsed=11)
        current = project_worker_events(log.iter_events(), WorkerEventView(running_counts=[]))
        assert current.running_counts == [(1, 1), (2, 2), (3, 0), (101, 1), (110, 0)]
        report = write_run_report(tmp_path).read_text(encoding="utf-8")
        assert "peak-concurrency: `2` (includes root); median: `1`" in report
        assert "| review | review | interrupted | 1.0 |" in report
    finally:
        log.close()


def test_manager_status_invalidates_cached_report_as_soon_as_followup_is_accepted() -> None:
    with TemporaryDirectory(prefix="forchat-delivery-manager-") as temporary:
        root = Path(temporary)
        log = _history(root / "runs" / "delivery")
        manager = RunManager(root / "runs", root / "workflows", provider_factory=lambda: None)
        try:
            log.read()
            assert manager.status("delivery")["last_report"]["summary"] == "OLD PASS"
            log.append("worker_followup_requested", worker_id="n002-child", delivery=2,
                       sender="n001-manager", message="Repair", ts=10)
            log.read()
            assert manager.status("delivery")["last_report"] is None
            log.append("worker_followup_started", worker_id="n002-child", delivery=2, ts=11)
            log.append("worker_started", worker_id="n002-child", template="child", delivery=2, ts=12)
            _complete(log, "NEW FAILURE", delivery=2, ts=14, verdict="FAIL")
            log.read()
            current = manager.status("delivery")["last_report"]
            assert current["summary"] == "NEW FAILURE" and current["verdict"] == "FAIL"
        finally:
            log.close()


def test_run_report_excludes_queued_time_and_matches_returns_to_their_delivery(tmp_path):
    log = EventLog(tmp_path)
    try:
        entries = (
            ("worker_created", 1, {"worker_id": "root", "template": "manager"}),
            ("worker_started", 2, {"worker_id": "root", "delivery": 1}),
            ("tool_call", 4, {"worker_id": "root", "delivery": 1, "tool": "wait_workers"}),
            ("worker_created", 5, {"worker_id": "queued", "parent": "root", "template": "review"}),
            ("worker_queued", 6, {"worker_id": "queued", "delivery": 1}),
            ("worker_started", 8, {"worker_id": "root", "delivery": 2}),
            ("tool_call", 11, {"worker_id": "root", "delivery": 2, "tool": "wait_workers"}),
            ("tool_result", 13, {"worker_id": "root", "delivery": 1, "tool": "wait_workers", "result": "Done"}),
            ("run_finished", 21, {"status": "failed", "elapsed": 20}),
        )
        for kind, timestamp, details in entries:
            log.append(kind, ts=timestamp, **details)
        report = write_run_report(tmp_path).read_text(encoding="utf-8")
        assert "- workers: `2`" in report
        assert "| queued |" not in report
        assert "- current deliveries without a start: `1`" in report
        assert "- root wait_workers: `9.0s` across 1 returned calls" in report
    finally:
        log.close()


def test_cancelled_followup_remains_killed_and_keeps_old_success_only_in_history() -> None:
    with TemporaryDirectory(prefix="forchat-delivery-cancel-") as temporary:
        log = _history(Path(temporary))
        try:
            log.append("worker_followup_requested", worker_id="n002-child", delivery=2,
                       sender="n001-manager", message="Repair", ts=10)
            log.append("worker_followup_cancelled", worker_id="n002-child", status="killed", ts=11)
            log.append("run_finished", status="killed", workers=2, ts=12)
            replay = Replay(log)
            child = next(row for row in replay.graph()["nodes"] if row["id"] == "n002-child")
            assert child["status"] == "killed" and child["summary"] == ""
            assert "OLD PASS" not in replay.summary() and "OLD PASS" in replay.review()
        finally:
            log.close()


def test_resumed_run_does_not_present_the_previous_root_report_as_current() -> None:
    from forchat.runs import detached_executor_status

    with TemporaryDirectory(prefix="forchat-delivery-resume-") as temporary:
        directory = Path(temporary)
        log = EventLog(directory)
        try:
            log.append("worker_created", worker_id="n001-entry", template="entry", parent=None, ts=1)
            log.append("worker_started", worker_id="n001-entry", template="entry", ts=2)
            log.append("worker_done", worker_id="n001-entry", status="done", ts=3)
            log.append("report", worker_id="n001-entry", ts=4,
                       report={"summary": "PREVIOUS ROOT PASS", "verdict": "PASS"})
            log.append("run_finished", status="done", elapsed=4, ts=5)
            log.append("run_resumed", workers=1, ts=10)
            log.append("worker_created", worker_id="n002-entry", template="entry", parent=None, ts=11)
            log.append("worker_started", worker_id="n002-entry", template="entry", ts=12)
            report = write_run_report(directory).read_text(encoding="utf-8")
            assert "PREVIOUS ROOT PASS" not in report and "- verdict: `PASS`" not in report
            assert f"- status: `{detached_executor_status(directory)}`" in report
            assert "PREVIOUS ROOT PASS" in Replay(log).review()
        finally:
            log.close()


def test_latest_root_must_deliver_its_own_report_before_a_final_summary_exists() -> None:
    events = [
        {"type": "worker_created", "worker_id": "root-1", "parent": None},
        {"type": "worker_done", "worker_id": "root-1", "status": "done"},
        {"type": "report", "worker_id": "root-1", "report": {"summary": "OLD ROOT PASS"}},
        {"type": "worker_created", "worker_id": "root-2", "parent": None},
        {"type": "worker_started", "worker_id": "root-2"},
    ]
    assert project_worker_events(events).latest_report(root_only=True) is None


def test_shutdown_kill_is_terminal_for_the_new_delivery() -> None:
    for dispatched in (False, True):
        with TemporaryDirectory(prefix="forchat-delivery-shutdown-") as temporary:
            log = _history(Path(temporary))
            try:
                log.append("worker_followup_requested", worker_id="n002-child", delivery=2,
                           sender="n001-manager", message="Repair", ts=10)
                if dispatched:
                    log.append("worker_followup_started", worker_id="n002-child", delivery=2, ts=10.5)
                    log.append("worker_started", worker_id="n002-child", template="child", delivery=2, ts=11)
                log.append("worker_killed_on_shutdown", worker_id="n002-child", ts=12)
                log.append("run_finished", status="failed", workers=2, ts=13)
                child = next(row for row in Replay(log).graph()["nodes"] if row["id"] == "n002-child")
                assert child["status"] == "killed" and child["summary"] == ""
            finally:
                log.close()


def test_stop_request_is_not_completion_but_confirmed_hard_kill_is() -> None:
    with TemporaryDirectory(prefix="forchat-delivery-stop-") as temporary:
        log = _history(Path(temporary))
        try:
            log.append("worker_followup_started", worker_id="n002-child", delivery=2, ts=10)
            log.append("worker_started", worker_id="n002-child", template="child", delivery=2, ts=11)
            log.append("worker_force_stopped", worker_id="n002-child", ts=12)
            child = next(row for row in Replay(log).graph()["nodes"] if row["id"] == "n002-child")
            assert child["status"] == "running", "requesting cancellation does not finish in-flight work"
            log.append("worker_hard_killed", worker_id="n002-child", ts=13)
            child = next(row for row in Replay(log).graph()["nodes"] if row["id"] == "n002-child")
            assert child["status"] == "killed" and child["summary"] == ""
        finally:
            log.close()


@pytest.mark.parametrize("kind", ["worker_hard_killed", "worker_killed_on_shutdown", "worker_followup_cancelled",
                                  "worker_done", "report", "checks_result"])
def test_graph_publishes_only_the_current_deliveries_evidence(tmp_path, kind):
    run = tmp_path / "runs" / "current"
    log = _history(run)
    try:
        log.append("worker_followup_requested", worker_id="n002-child", delivery=2, message="Retest", ts=10)
        log.append("worker_started", worker_id="n002-child", delivery=2, ts=11)
        foreign = 1 if kind in ("worker_hard_killed", "worker_killed_on_shutdown", "worker_followup_cancelled") else 3
        log.append(kind, worker_id="n002-child", delivery=foreign, status="killed", passed=False, ts=12,
                   report={"status": "failed", "verdict": "FAIL", "summary": "Wrong delivery."})
        log.read()
        manager = RunManager(run.parent, tmp_path / "workflows", provider_factory=lambda: None)
        before = manager.graph(run.name, timeline=True)
        child = next(row for row in before["nodes"] if row["id"] == "n002-child")
        assert (child["delivery"], child["status"], child["summary"]) == (2, "running", "")
        point = next(item for item in before["timeline"] if item["type"] == kind and item["ts"] == 12)
        assert point["delivery"] == foreign
        log.append("checks_result", worker_id="n002-child", delivery=2, passed=True, ts=13)
        _complete(log, "CURRENT PASS", delivery=2, ts=14)
        if foreign == 1:
            # A delayed termination can also be recorded after the new result.
            log.append(kind, worker_id="n002-child", delivery=foreign, status="killed", ts=15)
        log.read()
        graph = manager.graph(run.name, timeline=True)
        child = next(row for row in graph["nodes"] if row["id"] == "n002-child")
        assert (child["delivery"], child["status"], child["summary"]) == (2, "done", "CURRENT PASS")
        checks = [item for item in graph["delivery"]["checks"] if item["worker"] == child["id"]]
        assert [(item["number"], item["status"]) for item in checks] == [(2, "passed")]
    finally:
        log.close()


def test_late_previous_delivery_spend_is_retained_without_reviving_its_success() -> None:
    with TemporaryDirectory(prefix="forchat-delivery-budget-") as temporary:
        log = _history(Path(temporary))
        try:
            log.append("worker_followup_requested", worker_id="n002-child", delivery=2,
                       sender="n001-manager", message="Repair", ts=10)
            log.append("worker_done", worker_id="n002-child", delivery=1, status="done", ts=11,
                       budget={"tokens": [80, 1000], "seconds": [3, 60]})
            log.append("worker_followup_cancelled", worker_id="n002-child", status="killed", ts=12)
            replay = Replay(log)
            child = next(row for row in replay.graph()["nodes"] if row["id"] == "n002-child")
            assert child["tokens"] == 80 and child["status"] == "killed"
            assert child["summary"] == "" and "OLD PASS" not in replay.summary()
        finally:
            log.close()


def test_auto_resume_continues_the_latest_root_instead_of_creating_another_root() -> None:
    with TemporaryDirectory(prefix="forchat-delivery-roots-") as temporary:
        directory = Path(temporary)
        workflow = WorkflowDef.from_dict({
            "name": "roots", "entry": "entry", "workers": {
                "entry": {"role": "Complete the requested work and call report.", "tools": ["report"]},
            },
        }, base_dir=directory)
        runtimes = []

        def runtime():
            provider = FakeProvider(lambda _: tool_chunks([
                ("report", {"summary": "Completed current root", "verdict": "PASS"}),
            ]))
            instance = Runtime(workflow, provider, directory)
            runtimes.append(instance)
            return instance

        try:
            first = runtime()
            first.start("first root")
            second = runtime()
            latest = second.start("second root")
            # A later resume reached worker_started but crashed before its next snapshot/report.
            interrupted = EventLog(directory)
            interrupted.append("worker_started", worker_id=latest.id, template="entry", delivery=latest.delivery)
            interrupted.close()
            restored = runtime()
            continued = restored.auto_resume()
            assert continued.id == latest.id and len(restored.workers) == 2
        finally:
            for instance in runtimes:
                instance.scheduler.shutdown()
                instance.log.close()


def test_manager_announces_done_after_report_and_retains_workspace() -> None:
    with TemporaryDirectory(prefix="forchat-delivery-cleanup-") as temporary:
        root = Path(temporary)
        folder = root / "workflows" / "leaf"
        folder.mkdir(parents=True)
        (folder / "workflow.json").write_text(json.dumps({
            "name": "leaf", "entry": "entry", "workers": {
                "entry": {"role": "Complete the task and report.", "tools": ["report"]},
            },
        }), encoding="utf-8")
        def provider():
            return FakeProvider(lambda _: tool_chunks([
                ("report", {"summary": "Work complete", "verdict": "PASS"}),
            ]))
        manager = RunManager(root / "runs", root / "workflows", provider_factory=provider)
        entered, release, cleaned = threading.Event(), threading.Event(), threading.Event()
        from forchat.run_report import write_run_report
        workspaces = []

        def blocked_report(directory):
            workspaces.append(directory / "workspace")
            entered.set()
            assert release.wait(5)
            result = write_run_report(directory)
            cleaned.set()
            return result

        with patch("forchat.run_report.write_run_report", blocked_report):
            started = manager.start("leaf", "complete work")
            try:
                assert entered.wait(5)
                finalizing = manager.status(started["id"])
                assert finalizing["status"] == "running" and finalizing["alive"] is True
                release.set()
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    status = manager.status(started["id"])
                    if status["status"] == "done":
                        break
                    time.sleep(0.01)
                assert status["status"] == "done" and status["alive"] is False
                assert all(path.exists() for path in workspaces)
            finally:
                release.set()
                assert cleaned.wait(5)
                deadline = time.monotonic() + 5
                while started["id"] in manager.queue_snapshot()["active_runs"] and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert started["id"] not in manager.queue_snapshot()["active_runs"]


def main() -> int:
    return run("Worker current delivery views", [
        (name, value) for name, value in globals().items() if name.startswith("test_")
    ])


if __name__ == "__main__":
    raise SystemExit(main())
