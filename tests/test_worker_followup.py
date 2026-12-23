"""Same-worker follow-ups preserve context without overlapping executions."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks


def _report(summary: str, verdict="PASS"):
    return tool_chunks([("report", {"summary": summary, "verdict": verdict})])


def _workflow(**limits):
    return WorkflowDef.from_dict({
        "name": "followup", "version": 1, "entry": "root",
        "limits": {"max_concurrent": 2, "max_workers": 4, **limits},
        "workers": {
            "root": {"role": "parent", "can_spawn": ["child"],
                     "tools": ["spawn", "send_worker", "wait_workers", "report"]},
            "child": {"role": "implementer", "tools": ["write_fact", "read_facts", "report"]},
        },
    }, base_dir=Path.cwd())


def _run_followup(wait: bool):
    responder = TemplateResponder({
        "root": [
            tool_chunks([("spawn", {"template": "child", "task": "first", "wait": wait})]),
            tool_chunks([("wait_workers", {"worker_ids": ["n002-child"]})]),
            tool_chunks([("send_worker", {"worker_id": "n002-child", "message": "repair second"})]),
            tool_chunks([("wait_workers", {"worker_ids": ["n002-child"]})]),
            _report("parent complete"),
        ],
        "child": [
            tool_chunks([("write_fact", {"name": "known", "content": "retained"})]),
            _report("first complete"),
            tool_chunks([("read_facts", {})]),
            _report("second complete"),
        ],
    })
    provider = FakeProvider(responder)
    runtime = Runtime(_workflow(), provider, tmpdir())
    runtime.start("deliver")
    child = runtime.workers["n002-child"]
    assert child.report.summary == "second complete"
    assert child.status == "done" and len(runtime.workers) == 2
    assert child.budget.spent_tokens >= 80, "follow-up must retain cumulative budget"
    assert runtime.load_facts(child.id)["known"] == "retained"
    reports = runtime.log.query(type="report", worker_id=child.id)
    assert [item["report"]["summary"] for item in reports] == ["first complete", "second complete"]
    snapshot = runtime.load_worker_state(child.id)
    transcript = json.dumps(snapshot["messages"], ensure_ascii=False)
    assert "first complete" in transcript and "repair second" in transcript
    assert snapshot["reported"] is True
    child_inputs = [messages for messages in provider.seen if "模板 child" in messages[0]["content"]]
    assert any("repair second" in json.dumps(messages) for messages in child_inputs)
    return runtime


def test_sync_child_followup_preserves_context():
    _run_followup(True)


def test_async_child_followup_preserves_context():
    _run_followup(False)


def _completed_runtime(first_verdict="PASS"):
    runtime = Runtime(_workflow(), FakeProvider(TemplateResponder({"child": [
        _report("first complete", first_verdict), _report("second complete"),
    ]})), tmpdir())
    root = runtime._create_worker("root", "parent", None, 0)
    root.status = "running"
    runtime._run_active = True
    child = runtime._create_worker("child", "first", root, 1)
    runtime._run_child_worker(child)
    return runtime, root, child


def _close(runtime):
    runtime._run_active = False
    runtime.scheduler.shutdown()
    runtime.log.close()


def test_one_repair_from_a_completed_delivery_is_admitted_once():
    runtime, root, child = _completed_runtime("FAIL")
    # Hold dispatch outside the reservation lock to exercise a retried message
    # before the next worker execution starts.
    dispatch, reserved = runtime._dispatch_followup, []
    runtime._dispatch_followup = lambda target, future: reserved.append((target, future))
    try:
        args = {"worker_id": child.id, "after_delivery": 1, "message": "Recheck original issue A"}
        send = lambda: runtime._tool_send_worker(root, runtime.wf.workers[root.template], args)
        assert "已发送" in send()
        assert "未续派" in send()
        assert len(reserved) == 1
        target, future = reserved[0]
        dispatch(target, future)
        future.result(timeout=5)
        assert child.delivery == 2 and "未续派" in send()
        events = runtime.log.query(type="worker_followup_requested", worker_id=child.id)
        assert [e["delivery"] for e in events] == [2]
    finally:
        _close(runtime)


def test_followup_waits_for_old_hook_and_coalesces_messages():
    runtime = Runtime(_workflow(), FakeProvider(TemplateResponder({"child": [
        _report("first complete"), _report("second complete"),
    ]})), tmpdir())
    root = runtime._create_worker("root", "parent", None, 0)
    root.status = "running"
    runtime._run_active = True
    child = runtime._create_worker("child", "first", root, 1)
    entered, release = threading.Event(), threading.Event()
    original = runtime._run_hooks

    def hooks(worker, when):
        if worker.id == child.id and when == "on_done" and not entered.is_set():
            entered.set()
            assert release.wait(5)
        original(worker, when)

    runtime._run_hooks = hooks
    runtime._submit(child)
    try:
        assert entered.wait(5)
        assert runtime.post_message(child.id, "repair A", sender=root.id)
        next_delivery = runtime._futures[child.id]
        assert runtime.post_message(child.id, "repair B", sender=root.id)
        assert runtime._futures[child.id] is next_delivery
        assert child.report.summary == "first complete", "old finish still owns its report"
        assert len(runtime.log.query(type="worker_started", worker_id=child.id)) == 1
        release.set()
        next_delivery.result(timeout=5)
        assert child.report.summary == "second complete"
        assert len(runtime.log.query(type="worker_started", worker_id=child.id)) == 2
        assert len(runtime.log.query(type="worker_message", worker_id=child.id)) == 2
        assert all(event["status"] == "done" for event in runtime.log.query(type="worker_done"))
    finally:
        release.set()
        _close(runtime)


def test_followup_authorization_and_terminal_fences():
    runtime, root, child = _completed_runtime()
    try:
        sibling = runtime._create_worker("child", "unrelated", root, 1)
        assert not runtime.post_message(child.id, "unauthorized", sender=sibling.id)
        child.status = "killed"
        assert not runtime.post_message(child.id, "resurrect", sender=root.id)
        child.status = "done"
        runtime._run_active = False
        assert not runtime.post_message(child.id, "after run", sender="host")
        runtime._run_active = True
        runtime._hard_workers.add(child.id)
        assert not runtime.post_message(child.id, "hard budget", sender=root.id)
        runtime._hard_workers.clear()
        runtime._budget_tripped = True
        assert not runtime.post_message(child.id, "total budget", sender=root.id)
        runtime._budget_tripped = False
        runtime.run_deadline = time.time() - 1
        assert not runtime.post_message(child.id, "expired", sender=root.id)
    finally:
        _close(runtime)


def test_followup_clears_checks_but_preserves_identity_and_budget():
    runtime, root, child = _completed_runtime()
    child.checks_passed = child.hygiene_passed = True
    child.scope = ["src"]
    child.budget.charge(tokens=37, seconds=2)
    prior = child.budget.spent_tokens
    try:
        assert runtime.post_message(child.id, "second", sender=root.id)
        runtime._futures[child.id].result(timeout=5)
        assert child.checks_passed is None and child.hygiene_passed is None
        assert child.scope == ["src"] and child.depth == 1 and child.parent_id == root.id
        assert child.budget.spent_tokens > prior and child.budget.spent_seconds >= 2
    finally:
        _close(runtime)


def test_latest_delivery_snapshot_restores_interrupted_not_old_done():
    runtime, root, child = _completed_runtime()
    child.budget.charge(tokens=37)
    child.steps = 7
    state = runtime.load_worker_state(child.id)
    runtime._save_worker_state(child, state["messages"], 0, False)
    runtime.log.append("worker_queued", worker_id=child.id)
    runtime.log.append("worker_started", worker_id=child.id, template=child.template, depth=1)
    directory = runtime.dir
    _close(runtime)
    restored = Runtime(_workflow(), FakeProvider([]), directory)
    try:
        item = restored.workers[child.id]
        assert item.status == "interrupted" and item.report is None
        assert item.budget.spent_tokens == child.budget.spent_tokens and item.steps == 7
    finally:
        _close(restored)


def test_fork_payload_preserves_history_and_resume_metadata():
    runtime, root, child = _completed_runtime()
    child.inherited_messages = [{"role": "assistant", "content": "parent historical decision"}]
    child.budget.charge(tokens=37)
    try:
        payload = runtime._worker_payload(child)
        assert payload["worker"]["inherited_messages"] == child.inherited_messages
        assert payload["worker"]["budget"]["spent_tokens"] == child.budget.spent_tokens
        initial = runtime._initial_messages(child, runtime.wf.workers[child.template])
        transcript = json.dumps(initial, ensure_ascii=False)
        assert "历史" in transcript and "parent historical decision" in transcript
        assert "当前" in transcript and initial[-1]["content"] == child.task
    finally:
        _close(runtime)


def _hold_completed_child(runtime, child, *, asynchronous=True, hook="on_done"):
    entered, release = threading.Event(), threading.Event()
    original = runtime._run_hooks

    def hooks(worker, when):
        if worker.id == child.id and when == hook and not entered.is_set():
            entered.set()
            assert release.wait(5)
        original(worker, when)

    runtime._run_hooks = hooks
    if asynchronous:
        runtime._submit(child)
        thread = None
    else:
        thread = threading.Thread(target=runtime._run_child_worker, args=(child,))
        thread.start()
    assert entered.wait(5)
    return release, thread


def _held_runtime(limiter=None, concurrency=2, **options):
    runtime = Runtime(_workflow(max_concurrent=concurrency), FakeProvider(TemplateResponder({"child": [
        _report("first complete"), _report("second complete"),
    ]})), tmpdir(), worker_limiter=limiter)
    root = runtime._create_worker("root", "parent", None, 0)
    root.status = "running"
    runtime._run_active = True
    child = runtime._create_worker("child", "first", root, 1)
    release, thread = _hold_completed_child(runtime, child, **options)
    return runtime, root, child, release, thread


def test_on_report_and_sync_tail_messages_start_one_followup():
    for hook in ("on_report", "on_done"):
        runtime, root, child, release, thread = _held_runtime(asynchronous=False, hook=hook)
        try:
            assert runtime.post_message(child.id, "repair", sender=root.id)
            completion = runtime._futures[child.id]
            assert child.report.summary == "first complete"
            release.set()
            completion.result(timeout=5)
            thread.join(5)
            assert not thread.is_alive() and child.delivery == 2
            assert child.report.summary == "second complete"
        finally:
            release.set()
            thread.join(5)
            _close(runtime)


def test_pending_followup_reserves_capacity_and_rechecks_budget():
    runtime, root, child, release, _ = _held_runtime()
    try:
        runtime.max_workers = 2
        assert runtime.post_message(child.id, "repair", sender=root.id)
        pending = runtime._futures[child.id]
        assert runtime._create_worker("child", "excess", root, 1) is None
        runtime._budget_tripped = True
        release.set()
        pending.result(timeout=5)
        assert child.delivery == 1 and child.report is None and child.status == "interrupted"
        assert not runtime._followups and runtime.log.query(type="worker_followup_cancelled")
    finally:
        release.set()
        _close(runtime)


def test_stopping_or_missing_snapshot_settles_pending_followup():
    for mode in ("force", "missing", "cooperative"):
        runtime, root, child, release, _ = _held_runtime()
        try:
            assert runtime.post_message(child.id, "repair", sender=root.id)
            pending = runtime._futures[child.id]
            if mode == "missing":
                runtime.load_worker_state = lambda _: None
            elif mode == "cooperative":
                runtime._stop_events[child.id].set()
            else:
                assert runtime.force_stop(child.id)
            release.set()
            for _ in range(100):
                if pending.done() and not runtime._followups:
                    break
                time.sleep(0.01)
            assert pending.done() and not runtime._followups
            assert child.status == ("interrupted" if mode == "missing" else "killed")
            assert len(runtime.log.query(type="worker_started", worker_id=child.id)) == 1
        finally:
            release.set()
            _close(runtime)


def test_followup_reuses_bound_worktree():
    from forchat.primitives.workspace import RunWorkspace

    workspace = RunWorkspace.temporary()
    calls = []

    def factory(worker_id):
        assert worker_id not in calls, "a continuation must not create another worktree"
        calls.append(worker_id)
        path = workspace.root / worker_id
        path.mkdir()
        (path / "retained.txt").write_text("original", encoding="utf-8")
        return path

    runtime, root, child = _completed_runtime()
    runtime.workspace = workspace
    runtime.worktree_factory = factory
    runtime._bind_worker_workspace(child)
    path = child.workspace_path
    try:
        assert runtime.post_message(child.id, "repair", sender=root.id)
        runtime._futures[child.id].result(timeout=5)
        assert calls == [child.id] and child.workspace_path == path
        assert (Path(path) / "retained.txt").read_text(encoding="utf-8") == "original"
    finally:
        _close(runtime)
        workspace.cleanup()


def test_process_followup_transports_fork_messages_and_cumulative_budget():
    from forchat import exec as exec_mod

    script = tmpdir() / "script.json"
    script.write_text(json.dumps([_report("process complete")]), encoding="utf-8")
    with patch.dict(os.environ, {"FORCHAT_CHILD_SCRIPT": str(script)}):
        runtime = Runtime(_workflow(), FakeProvider([]), tmpdir(), process_workers=True,
                          spawn_process=exec_mod.spawn)
        root = runtime._create_worker("root", "parent", None, 0)
        root.status = "running"
        runtime._run_active = True
        child = runtime._create_worker("child", "first", root, 1)
        child.inherited_messages = [{"role": "assistant", "content": "historical parent choice"}]
        child.budget.charge(tokens=37)
        try:
            runtime._run_child_worker(child)
            prior = child.budget.spent_tokens
            assert child.status == "done"
            assert runtime.post_message(child.id, "repair process second", sender=root.id)
            runtime._futures[child.id].result(timeout=10)
            state = runtime.load_worker_state(child.id)
            transcript = json.dumps(state["messages"], ensure_ascii=False)
            assert "historical parent choice" in transcript and "repair process second" in transcript
            assert child.delivery == 2 and child.budget.spent_tokens > prior > 37
            assert state["reported"] is True
        finally:
            _close(runtime)


def test_stop_does_not_finish_running_submission_before_execution_returns():
    runtime, root, child, release, _ = _held_runtime(hook="on_report")
    completion = runtime._futures[child.id]
    try:
        assert runtime.force_stop(child.id)
        assert not completion.done(), "running work must not look completed when cancellation is requested"
        release.set()
        completion.result(timeout=5)
    finally:
        release.set()
        _close(runtime)


def test_message_during_final_provider_round_is_consumed_after_report():
    entered, release = threading.Event(), threading.Event()
    counter = [0]

    def respond(messages):
        counter[0] += 1
        if counter[0] == 1:
            entered.set()
            assert release.wait(5)
        return _report(f"delivery {counter[0]}")

    runtime = Runtime(_workflow(), FakeProvider(respond), tmpdir())
    root = runtime._create_worker("root", "parent", None, 0)
    root.status = "running"
    runtime._run_active = True
    child = runtime._create_worker("child", "first", root, 1)
    runtime._submit(child)
    try:
        assert entered.wait(5) and child.report is None
        first_future = runtime._futures[child.id]
        assert runtime.post_message(child.id, "late repair", sender=root.id)
        release.set()
        first_future.result(timeout=5)
        assert child.report.summary == "delivery 2" and child.delivery == 2
        assert len(runtime.log.query(type="worker_message", worker_id=child.id)) == 1
    finally:
        release.set()
        _close(runtime)


def test_followup_keeps_original_admission_slot():
    from forchat.worker_limiter import WorkerLimiter

    class CountingLimiter(WorkerLimiter):
        acquisitions = 0

        def acquire(self, timeout=None):
            self.acquisitions += 1
            return super().acquire(timeout)

    limiter = CountingLimiter(1)
    runtime, root, child, release, _ = _held_runtime(limiter=limiter, concurrency=1)
    first = runtime._futures[child.id]
    try:
        assert runtime.post_message(child.id, "repair", sender=root.id)
        second = runtime._futures[child.id]
        release.set()
        second.result(timeout=5)
        first.result(timeout=5)
        assert limiter.acquisitions == 1 and limiter.active == 0
    finally:
        release.set()
        _close(runtime)


def test_snapshot_ahead_of_events_does_not_restore_previous_pass():
    runtime, root, child = _completed_runtime()
    state = runtime.load_worker_state(child.id)
    child.delivery = 2
    messages = state["messages"] + [{"role": "user", "content": "persisted repair"}]
    runtime._save_worker_state(child, messages, 0, False)
    directory = runtime.dir
    _close(runtime)
    restored = Runtime(_workflow(), FakeProvider([]), directory)
    try:
        item = restored.workers[child.id]
        assert item.delivery == 2 and item.status == "interrupted" and item.report is None
    finally:
        _close(restored)


def test_failed_child_can_repair_without_new_instance():
    runtime, root, child = _completed_runtime("FAIL")
    try:
        assert child.status == "failed"
        assert runtime.post_message(child.id, "fix original failure", sender=root.id)
        runtime._futures[child.id].result(timeout=5)
        assert child.status == "done" and child.report.summary == "second complete"
        reports = runtime.log.query(type="report", worker_id=child.id)
        assert [item["report"]["verdict"] for item in reports] == ["FAIL", "PASS"]
    finally:
        _close(runtime)


def main():
    return run("worker 续派自检", [
        (name, value) for name, value in globals().items() if name.startswith("test_")
    ])


if __name__ == "__main__":
    raise SystemExit(main())


def test_file_repair_request_cannot_reassign_another_owners_path():
    runtime, root, child = _completed_runtime()
    try:
        child.scope = ["crypto"]
        result = runtime._tool_send_worker(root, runtime.wf.workers[root.template], {
            "worker_id": child.id, "message": "Implement the storage interface",
            "write_paths": ["storage/index.ts"], "after_delivery": child.delivery,
        })
        assert "未向" in result and "storage/index.ts" in result
        assert child.delivery == 1 and not runtime._followups
    finally:
        _close(runtime)
