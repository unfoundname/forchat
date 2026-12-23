from concurrent.futures import Future

import pytest

from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.workflows import runtime as runtime_module
from forchat.workflows import runtime_wait


class Clock:
    elapsed = 0.0

    def time(self):
        return 10.0 + self.elapsed

    def monotonic(self):
        return self.elapsed

    def sleep(self, duration):
        self.elapsed += duration

    def wait(self, _cursor, duration):
        self.sleep(min(0.05,duration))


def wait_runtime(tmp_path, provider, worker_wall=0):
    workflow = WorkflowDef.from_dict({
        "name": "deadline", "entry": "parent",
        "workers": {
            "parent": {"role": "coordinate", "tools": ["spawn", "wait_workers"], "can_spawn": ["child"],
                       "budget": {"wall_seconds": worker_wall}},
            "child": {"role": "work", "tools": ["report"]},
        },
    }, base_dir=tmp_path)
    runtime = Runtime(workflow, provider, tmp_path)
    parent = runtime._create_worker("parent", "coordinate", None, 0)
    return runtime, parent, workflow.workers["parent"]


@pytest.mark.parametrize(("run_remaining", "worker_wall", "timeout", "expected", "reason"), [
    (0.25, 100, 3, 0.25, "整次运行的剩余时间已用完"),
    (20, 2, 3, 0.25, "调用 worker 的剩余时间已用完"),
    (0, 0, 3, 0, "整次运行的剩余时间已用完"),
    (None, 0, 3, 3, "本次等待时长已到"),
    (None, 0, 900, 900, "本次等待时长已到"),
    (None, 0, 0.125, 0.125, "本次等待时长已到"),
    (400, 0, 900, 400, "整次运行的剩余时间已用完"),
    (None, 0, None, 120, "本次等待时长已到"),
])
def test_wait_workers_uses_current_deadline_without_stopping_child(
    tmp_path, monkeypatch, run_remaining, worker_wall, timeout, expected, reason,
):
    runtime, parent, template = wait_runtime(tmp_path, FakeProvider([]), worker_wall)
    child = runtime._create_worker("child", "download", parent, 1)
    child.status = "running"
    future = runtime._futures[child.id] = Future()

    clock = Clock()
    monkeypatch.setattr(runtime_module, "time", clock)
    monkeypatch.setattr(runtime_wait, "time", clock)
    monkeypatch.setattr(runtime._mailbox(parent.id), "wait", clock.wait)
    parent.budget.charge(seconds=1)
    runtime._charge_worker_wall(parent)
    clock.sleep(0.75)  # Current model round has not yet been charged.
    runtime.run_deadline = None if run_remaining is None else clock.time() + run_remaining
    started = clock.monotonic()

    args = {} if timeout is None else {"timeout_seconds": timeout}
    try:
        result = runtime._tool_wait_workers(parent, template, args)
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()

    assert clock.monotonic() - started == pytest.approx(expected)
    assert reason in result
    assert "仍在运行" in result
    assert not future.done()
    assert child.status == "running"
    assert "wall_charge_at" not in parent.execution_state()


@pytest.mark.parametrize("timeout", [True, None, "later", 0, -3, float("inf"), float("nan"), 10 ** 400])
def test_wait_workers_rejects_invalid_timeout(tmp_path, timeout):
    runtime, parent, template = wait_runtime(tmp_path, FakeProvider([]))
    try:
        result = runtime._tool_wait_workers(parent, template, {"timeout_seconds": timeout})
        assert "timeout_seconds" in result and "错误" in result
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()


def test_long_wait_joins_finished_child_in_one_tool_call(tmp_path, monkeypatch):
    runtime, parent, template = wait_runtime(tmp_path, FakeProvider([]))
    child = runtime._create_worker("child", "build", parent, 1)
    child.status = "running"
    future = runtime._futures[child.id] = Future()

    class BuildClock(Clock):
        def sleep(self, duration):
            super().sleep(duration)
            if self.elapsed >= 240 and not future.done():
                child.status = "done"
                future.set_result(None)

    clock = BuildClock()
    monkeypatch.setattr(runtime_module, "time", clock)
    monkeypatch.setattr(runtime_wait, "time", clock)
    monkeypatch.setattr(runtime._mailbox(parent.id), "wait", clock.wait)
    try:
        result = runtime._tool_wait_workers(parent, template, {"timeout_seconds": 900, "until": "any"})
        assert 240 <= clock.elapsed < 241
        assert "至少一个 worker 结束" in result and f"{child.id}: done" in result
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()


def test_wait_workers_resolves_short_numbers_for_own_children(tmp_path, monkeypatch):
    runtime, parent, template = wait_runtime(tmp_path, FakeProvider([]))
    child = runtime._create_worker("child", "assemble", parent, 1)
    other_parent = runtime._create_worker("parent", "different branch", None, 0)
    other_child = runtime._create_worker("child", "different result", other_parent, 1)
    child.status = other_child.status = "running"
    future = runtime._futures[child.id] = Future()
    other_future = runtime._futures[other_child.id] = Future()

    class BuildClock(Clock):
        def sleep(self, duration):
            super().sleep(duration)
            if self.elapsed >= 0.1 and not future.done():
                child.status = "done"
                future.set_result(None)

    clock = BuildClock()
    monkeypatch.setattr(runtime_module, "time", clock)
    monkeypatch.setattr(runtime_wait, "time", clock)
    monkeypatch.setattr(runtime._mailbox(parent.id), "wait", clock.wait)
    try:
        result = runtime._tool_wait_workers(parent, template, {
            "worker_ids": [child.id.partition("-")[0], other_child.id.partition("-")[0]],
            "timeout_seconds": 1,
        })
        assert 0.1 <= clock.elapsed < 1
        assert f"{child.id}: done" in result
        assert other_child.id not in result
        assert not other_future.done()
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()


@pytest.mark.parametrize("stop_during_wait", [False, True])
def test_wait_workers_returns_when_the_caller_is_stopped(tmp_path, monkeypatch, stop_during_wait):
    runtime, parent, template = wait_runtime(tmp_path, FakeProvider([]))
    parent.status = "running"
    child = runtime._create_worker("child", "continue background work", parent, 1)
    child.status = "running"
    future = runtime._futures[child.id] = Future()

    def stop_parent():
        result = runtime._tool_stop_worker(child, runtime.wf.workers["child"], {"worker_id": parent.id})
        assert "已请求停止" in result

    class StopClock(Clock):
        def sleep(self, duration):
            first_poll = self.elapsed == 0
            super().sleep(duration)
            if first_poll and stop_during_wait:
                stop_parent()

    clock = StopClock()
    monkeypatch.setattr(runtime_module, "time", clock)
    monkeypatch.setattr(runtime_wait, "time", clock)
    monkeypatch.setattr(runtime._mailbox(parent.id), "wait", clock.wait)
    try:
        if not stop_during_wait:
            stop_parent()

        result = runtime._tool_wait_workers(parent, template, {})

        assert clock.elapsed == pytest.approx(0.05 if stop_during_wait else 0)
        assert "调用 worker 已收到停止请求" in result
        assert "仍在运行" in result and child.status == "running"
        assert not future.done() and child.id not in runtime._stop_events
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()


@pytest.mark.parametrize(("verdict", "status"), [("PASS", "done"), ("FAIL", "failed")])
@pytest.mark.parametrize("pending_sibling", [False, True])
def test_wait_any_returns_for_completed_inline_worker(tmp_path, monkeypatch, verdict, status, pending_sibling):
    provider = FakeProvider([tool_chunks([("report", {"verdict": verdict, "summary": "inline result"})])])
    runtime, parent, template = wait_runtime(tmp_path, provider)
    try:
        runtime._tool_spawn(parent, template, {"template": "child", "task": "inline", "wait": True})
        inline = runtime.workers["n002-child"]
        assert inline.id not in runtime._futures and inline.status == status
        ids = [inline.id]
        if pending_sibling:
            sibling = runtime._create_worker("child", "background", parent, 1)
            sibling.status = "running"
            future = runtime._futures[sibling.id] = Future()
            ids.append(sibling.id)
        clock = Clock()
        monkeypatch.setattr(runtime_wait, "time", clock)
        monkeypatch.setattr(runtime._mailbox(parent.id), "wait", clock.wait)
        monkeypatch.setattr(runtime_module, "time", clock)

        result = runtime._tool_wait_workers(parent, template, {
            "worker_ids": ids, "until": "any", "timeout_seconds": 3,
        })

        assert clock.elapsed == 0
        assert "至少一个 worker 结束" in result and f"{inline.id}: {status}" in result
        if pending_sibling:
            assert f"{sibling.id}: 仍在运行（继续在后台执行）" in result
            assert not future.done()
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()

@pytest.mark.parametrize("cause", ["message", "child", "stop"])
def test_wait_is_signalled_without_polling_and_no_lost_wake(tmp_path, monkeypatch, cause):
    runtime, parent, tpl = wait_runtime(tmp_path, FakeProvider([]))
    child = runtime._create_worker("child", "assemble", parent, 1)
    parent.status = child.status = "running"
    future = runtime._futures[child.id] = Future()
    box = runtime._mailbox(parent.id)
    parent_wait = box.wait
    waited = []

    def race(cursor, timeout):
        # Exactly after the predicate check and before entering the wait.
        waited.append(timeout)
        assert timeout >= 1 and len(waited) == 1
        if cause == "message":
            runtime._queue_input(parent, "urgent", sender=child.id)
        elif cause == "child":
            child.status = "done"
            future.set_result(None)
        else:
            runtime.force_stop(parent.id)
        assert parent_wait(cursor, 0.01)

    try:
        monkeypatch.setattr(box, "wait", race)
        runtime._queue_input(parent, "FYI", kind="progress", sender=child.id)
        result = runtime._tool_wait_workers(parent, tpl, {"timeout_seconds": 2})
        assert len(waited)==1
        assert result.value["wake"] == cause
        assert runtime.log.query(type="worker_awakened")[-1]["reason"] == cause
        assert future.done() == (cause == "child")
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()


def test_requirement_coordinator_inherits_run_clock_even_after_four_hours(tmp_path):
    from test_requirement_plan import _workflow

    rt = Runtime(_workflow(), FakeProvider([]), tmp_path)
    try:
        root = rt._create_worker("root", "Deliver", None, 0)
        rt._root_id = root.id
        root.budget.charge(seconds=14401)
        rt.run_deadline = runtime_module.time.time() + 30
        assert rt._worker_interrupt_reason(root) is None
        rt.run_deadline = runtime_module.time.time() - 1
        assert rt._worker_interrupt_reason(root) == "wall_clock"
    finally:
        rt.scheduler.shutdown()
        rt.log.close()


def test_an_explicit_root_timeout_interrupts_outstanding_work_without_signing(tmp_path):
    rt, root, _ = wait_runtime(tmp_path, FakeProvider([]), worker_wall=2)
    rt._root_id = root.id
    child = rt._create_worker("child", "Do work", root, 1)
    child.status = root.status = "running"
    root.budget.charge(seconds=2.1)
    try:
        assert rt._worker_interrupt_reason(root) == "wall_clock"
        assert rt._worker_interrupt_reason(child) is None
        rt._finish(root, "wall_clock", reported=False)
        assert rt._worker_interrupt_reason(child) == "stopped"
        assert not rt._continuation_cancelled.is_set()
        assert root.status == "failed" and root.report.verdict != "PASS"
        assert not rt.log.query(type="stop_all_requested")
    finally:
        rt.scheduler.shutdown()
        rt.log.close()


def test_timed_out_project_shows_the_real_termination_not_a_prior_review(tmp_path):
    from types import SimpleNamespace

    from forchat.primitives.worker_events import project_worker_events
    from forchat.project_retry import annotate_project_runs
    from forchat.run_history import root_delivery_outcome

    view=project_worker_events([
        {"type":"worker_created","worker_id":"owner","template":"root","parent":None,"ts":1},
        {"type":"worker_started","worker_id":"owner","delivery":1,"ts":2},
        {"type":"worker_done","worker_id":"owner","delivery":1,"reason":"wall_clock","reported":False,
         "status":"failed","budget":{"seconds":[14400.01,14400]},"ts":14402},
        {"type":"run_finished","status":"failed","ts":14702},
    ])
    outcome=root_delivery_outcome(view)
    assert outcome["outcome"]=="wall_clock" and "时限" in outcome["outcomeDetail"]
    binding={"session_id":"s","last_rejection":{"run_id":"case","reason":"Old review"}}
    tasks=SimpleNamespace(_directory=lambda project:tmp_path,_state=lambda directory:binding)
    row={"id":"case","sessionId":"s","status":"failed",**outcome}
    annotate_project_runs(tasks,{"id":"project","runs":[row]},binding)
    assert "时限" in row["failureReason"] and "Old review" not in row["failureReason"]
    assert binding["last_rejection"]["reason"]=="Old review" and row["canRetry"]
