"""Confirmed input survives crashes before and after snapshot acknowledgement."""
import json

import pytest
from test_run_continuation import definition, initial, report

from forchat.primitives import Runtime
from forchat.providers import FakeProvider, tool_chunks


def inflight(directory):
    runtime = Runtime(definition(), FakeProvider([]), directory)
    root = runtime._create_worker("root", "original root", None, 0)
    child = runtime._create_worker("child", "original child", root, 1)
    runtime._root_id = root.id
    runtime._run_active = True
    for worker in (root, child):
        worker.status = "running"
        runtime.log.append("worker_started", worker_id=worker.id, delivery=1)
        runtime._save_worker_state(worker, runtime._initial_messages(worker, runtime.wf.workers[worker.template]), 0, False)
    return runtime, root, child


def close(runtime):
    runtime._run_active = False
    runtime.scheduler.shutdown()
    runtime.log.close()


@pytest.mark.parametrize("checkpoint", ["queued", "injected", "saved"])
def test_input_replay_is_once_per_snapshot_boundary(tmp_path, checkpoint):
    original, root, child = inflight(tmp_path)
    assert original.steer(root.id, "host_input_marker")
    assert original.post_message(child.id, "child_input_marker", sender=root.id)
    if checkpoint != "queued":
        for worker in (root, child):
            state = original.load_worker_state(worker.id)
            original._inject_mailbox(worker, state["messages"])
            if checkpoint == "saved":
                original._save_worker_state(worker, state["messages"], 0, False)
    close(original)
    root_turns = [0]

    def respond(messages):
        # System pins the accepted instruction for compaction; count actual user injections.
        text = json.dumps([item for item in messages if item.get("role") == "user"])
        if "模板 child" in messages[0]["content"]:
            assert text.count("child_input_marker") == 1
            return report("PASS", "child continued")
        assert text.count("host_input_marker") == 1
        root_turns[0] += 1
        if root_turns[0] == 1:
            return tool_chunks([("wait_workers", {"worker_ids": [child.id], "timeout_seconds": 5})])
        return report("PASS", "complete")

    restored = Runtime(definition(), FakeProvider(respond), tmp_path)
    assert restored.auto_resume().status == "done"
    assert len(restored.workers) == 2
    again = Runtime(definition(), FakeProvider([]), tmp_path)
    assert all(again._mailbox_size(wid) == 0 for wid in again.workers)
    close(again)


def test_requested_followup_is_not_duplicated_during_restore(tmp_path):
    original = initial(tmp_path)
    root, child = original.workers["n001-root"], original.workers["n002-child"]
    root.status, original._run_active = "running", True
    original._dispatch_followup = lambda *_: None  # Crash before reserved work starts.
    assert original.post_message(child.id, "queued_followup_marker", sender=root.id)
    close(original)

    def respond(messages):
        if "模板 child" in messages[0]["content"]:
            assert json.dumps(messages).count("queued_followup_marker") == 1
        return report("PASS", "continued")

    restored = Runtime(definition(), FakeProvider(respond), tmp_path)
    restored.auto_resume()
    assert restored.workers[child.id].delivery == 2


def test_input_after_last_round_starts_one_new_delivery(tmp_path):
    original, root, child = inflight(tmp_path)
    assert original.post_message(child.id, "tail_marker", sender=root.id)
    original.log.append("worker_done", worker_id=child.id, delivery=1, status="done")
    original.log.append("report", worker_id=child.id, delivery=1, report={
        "worker_id": child.id, "status": "done", "verdict": "PASS", "summary": "prior task completed"})
    close(original)

    def respond(messages):
        if "模板 child" in messages[0]["content"]:
            assert json.dumps(messages).count("tail_marker") == 1
        return report("PASS", "new task completed")

    restored = Runtime(definition(), FakeProvider(respond), tmp_path)
    restored.auto_resume()
    assert restored.workers[child.id].delivery == 2


def test_single_worker_entrypoint_cannot_bypass_run_lease(tmp_path):
    original = initial(tmp_path)
    restored = Runtime(definition(), FakeProvider([]), tmp_path)
    with original.log.execution_lock(), pytest.raises(RuntimeError, match="already executing"):
        restored.resume_worker("n002-child")
    assert restored.workers["n002-child"].report is not None
    close(restored)


def test_legacy_followup_without_sequence_still_restores(tmp_path):
    original = initial(tmp_path)
    original.log.append("worker_followup_requested", worker_id="n002-child", delivery=2,
                        sender="n001-root", message="legacy_tail_marker")
    close(original)

    def respond(messages):
        if "模板 child" in messages[0]["content"]:
            assert json.dumps(messages).count("legacy_tail_marker") == 1
        return report("PASS", "legacy continued")

    restored = Runtime(definition(), FakeProvider(respond), tmp_path)
    restored.auto_resume()
    assert restored.workers["n002-child"].delivery == 2


@pytest.mark.parametrize("cancel_queued", [False, True])
def test_async_acceptance_reserves_lease_before_second_manager_can_queue(tmp_path, monkeypatch, cancel_queued):
    from forchat.server import RunManager

    package = tmp_path / "workflows/leaf/workflow.json"
    package.parent.mkdir(parents=True)
    package.write_text(json.dumps({"name": "leaf", "entry": "root",
        "limits": {"shared_workspace": True}, "workers": {
            "root": {"role": "parent", "tools": ["report"]}}}), encoding="utf-8")
    directory = tmp_path / "runs/existing"
    directory.mkdir(parents=True)
    (directory / "workflow.json").write_bytes(package.read_bytes())
    from forchat.primitives import WorkflowDef

    Runtime(WorkflowDef.load(package), FakeProvider([report("FAIL", "unfinished")]), directory).start("goal")

    class HoldingPool:
        def submit(self, task):
            self.task = task

    pool = HoldingPool()
    first = RunManager(tmp_path / "runs", tmp_path / "workflows",
                       lambda: FakeProvider([report("PASS", "complete")]), thread_pool=pool)
    later_pool = HoldingPool()
    later_provider = FakeProvider([report("PASS", "complete")])
    second = RunManager(tmp_path / "runs", tmp_path / "workflows", lambda: later_provider, thread_pool=later_pool)
    assert first.resume("existing", text="accepted_goal_A")
    with pytest.raises(RuntimeError, match="already executing"):
        second.resume("existing", text="must_not_accept_goal_B")
    if cancel_queued:
        def fail_to_persist(*args, **kwargs):
            raise OSError("journal unavailable")

        with monkeypatch.context() as failed:
            failed.setattr(first._runtimes["existing"].log, "append", fail_to_persist)
            with pytest.raises(OSError, match="journal unavailable"):
                first.stop("existing")
            assert first.status("existing")["status"] == "queued"
        assert first.stop("existing") == 1
        assert second.resume("existing", text="new_goal_C")
    pool.task()
    if cancel_queued:
        later_pool.task()
        assert later_provider.calls == 1
        inputs = json.dumps(later_provider.seen, ensure_ascii=False)
        assert "accepted_goal_A" not in inputs
        assert "new_goal_C" in inputs
    from forchat.primitives import EventLog

    log = EventLog(directory)
    queued = log.query(type="user_steering_queued")
    cancellations = log.query(type="user_steering_cancelled")
    log.close()
    if cancel_queued:
        assert [row["text"] for row in queued] == ["accepted_goal_A", "new_goal_C"]
        cancelled, = cancellations
        assert cancelled["worker_id"] == queued[0]["worker_id"]
        assert cancelled["input_seq"] == queued[0]["input_seq"] < queued[1]["input_seq"]
    else:
        assert [row["text"] for row in queued] == ["accepted_goal_A"]
        assert not cancellations


def test_root_cannot_finish_over_confirmed_unread_input(tmp_path):
    runtime, root, _ = inflight(tmp_path)
    template = runtime.wf.workers[root.template]
    assert runtime.steer(root.id, "new_requirement")
    args = {"verdict": "PASS", "summary": "complete"}
    assert "新指令" in runtime._tool_report(root, template, args)
    assert root.report is None
    messages = runtime._initial_messages(root, template)
    runtime._inject_mailbox(root, messages)
    assert runtime._tool_report(root, template, args) == "report 已记录"
    assert runtime.steer(root.id, "too_late") is False
    close(runtime)


def test_checked_root_must_join_its_dispatched_work(tmp_path):
    from concurrent.futures import Future

    runtime, root, child = inflight(tmp_path)
    template = runtime.wf.workers[root.template]
    template.require_checks = True
    root.checks_passed = True
    runtime._futures[child.id] = pending = Future()
    args = {"verdict": "PASS", "summary": "complete"}
    assert "未完成" in runtime._tool_report(root, template, args)
    assert root.report is None
    pending.set_result(None)
    assert runtime._tool_report(root, template, args) == "report 已记录"
    close(runtime)


def test_live_worker_intervention_checks_delivery_and_replays_once(tmp_path):
    original, root, child = inflight(tmp_path)
    try:
        assert not original.steer(child.id, "修改设置", expected_delivery=2, request_id="alpha-123")
        assert not original.force_stop(child.id, expected_delivery=2)
        assert not original.replace_worker(child.id, expected_delivery=2)
        for _ in range(2):
            assert original.steer(child.id, "修改设置", expected_delivery=1, request_id="alpha-123")
        assert not original.steer(child.id, "另一份指令", expected_delivery=1, request_id="alpha-123")
        assert not original.steer(root.id, "修改设置", expected_delivery=1, request_id="alpha-123")
        rows = original.log.query(type="user_steering_queued")
        assert len(rows) == 1 and rows[0]["worker_id"] == child.id and rows[0]["delivery"] == 1
        messages = original.load_worker_state(child.id)["messages"]
        original._inject_mailbox(child,messages)
        assert original._mailbox_size(root.id)==0
        assert len(original.log.query(type="user_steering",worker_id=child.id))==1
    finally:
        close(original)
