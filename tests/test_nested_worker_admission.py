from concurrent.futures import ThreadPoolExecutor
from math import isfinite
from threading import Barrier, Event, Timer
from time import time

import pytest

from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.worker_limiter import WorkerLimiter


def _run_nested(tmp_path, slots, limiter, *, hold_first_lead=None, queued=None):
    workflow = WorkflowDef.from_dict({
        "name": "nested-admission", "entry": "root",
        "limits": {"max_concurrent": slots, "max_depth": 3},
        "workers": {
            "root": {"role": "Delegate.", "tools": ["spawn_batch", "wait_workers", "report"], "can_spawn": ["lead"]},
            "lead": {"role": "Delegate and join.", "tools": ["spawn_batch", "wait_workers", "report"],
                     "can_spawn": ["leaf"]},
            "leaf": {"role": "Complete the work.", "tools": ["report"]},
        },
    }, base_dir=tmp_path)
    all_leads_running = Barrier(slots, timeout=8)
    observed = []

    def respond(messages):
        task = next(message["content"] for message in messages if message["role"] == "user")
        results = [message["content"] for message in messages if message["role"] == "tool"]
        if task == "root" and not results:
            children = [{"template": "lead", "task": f"lead-{i}"} for i in range(slots)]
            return tool_chunks([("spawn_batch", {"children": children, "wait": queued is None})])
        if task == "root" and queued is not None and len(results) == 1:
            queued.set()
            return tool_chunks([("wait_workers", {})])
        if task.startswith("lead-"):
            if not results:
                all_leads_running.wait()
                if hold_first_lead:
                    hold_first_lead()
                child = {"template": "leaf", "task": task.replace("lead-", "leaf-")}
                return tool_chunks([("spawn_batch", {"children": [child], "wait": False})])
            if len(results) == 1:
                return tool_chunks([("wait_workers", {})])
        if results:
            assert ": done" in results[-1], results[-1]
        if task != "root":
            observed.append((task, limiter.active, runtime.scheduler.stats()["running"]))
        return tool_chunks([("report", {"verdict": "PASS", "summary": task})])

    runtime = Runtime(workflow, FakeProvider(respond), tmp_path / "run", worker_limiter=limiter)
    timed_out = Event()

    def stop_stalled_run():
        timed_out.set()
        runtime.stop_all()

    watchdog = Timer(12, stop_stalled_run)
    watchdog.start()
    try:
        root = runtime.start("root")
        assert not timed_out.is_set(), "coordinators blocked while dispatching or joining their children"
        assert root.status == "done"
        assert len(runtime.workers) == 1 + 2 * slots
        assert all(w.report and w.report.verdict == "PASS" for w in runtime.workers.values())
        assert len(observed) == 2 * slots
        assert all(1 <= global_count <= slots and 1 <= local_count <= slots
                   for _, global_count, local_count in observed)
        assert runtime.scheduler.stats()["peak_running"] == slots
        assert runtime.scheduler.stats()["pending"] == runtime.scheduler.stats()["running"] == 0
    finally:
        watchdog.cancel()
        watchdog.join()
        runtime.log.close()


@pytest.mark.parametrize("slots", [1, 4])
def test_all_coordinators_can_dispatch_and_join_with_a_full_pool(tmp_path, slots):
    limiter = WorkerLimiter(slots)
    _run_nested(tmp_path, slots, limiter)
    assert limiter.active == 0


def test_another_run_can_dispatch_while_the_shared_slot_is_owned(tmp_path):
    limiter = WorkerLimiter(1)
    first_running, second_queued = Event(), Event()

    def await_other_dispatch():
        assert limiter.active == 1
        first_running.set()
        assert second_queued.wait(8), "the second root blocked submitting its first child"

    with ThreadPoolExecutor(max_workers=2) as roots:
        first = roots.submit(_run_nested, tmp_path / "first", 1, limiter, hold_first_lead=await_other_dispatch)
        assert first_running.wait(8)
        second = roots.submit(_run_nested, tmp_path / "second", 1, limiter, queued=second_queued)
        first.result(timeout=16)
        second.result(timeout=16)
    assert limiter.active == 0


@pytest.mark.parametrize("reason", ["stopped", "wall_clock"])
def test_interrupted_coordinator_finishes_while_another_run_owns_the_shared_slot(tmp_path, monkeypatch, reason):
    limiter = WorkerLimiter(1)
    lead_parked, leaf_completed = Event(), Event()
    allow_wait_check, other_owns_slot, release_other = Event(), Event(), Event()
    workflow = WorkflowDef.from_dict({
        "name": "interrupt-join", "entry": "root",
        "limits": {"max_concurrent": 1, "max_depth": 3},
        "workers": {
            "root": {"role": "Delegate.", "can_spawn": ["lead"], "tools": ["spawn_batch", "report"]},
            "lead": {"role": "Delegate.", "can_spawn": ["leaf"], "tools": ["spawn_batch", "report"]},
            "leaf": {"role": "Report.", "tools": ["report"]},
        },
    }, base_dir=tmp_path)

    def delegate(template):
        return tool_chunks([("spawn_batch", {"children": [{"template": template, "task": template}], "wait": True})])

    report = tool_chunks([("report", {"verdict": "PASS", "summary": "finished"})])
    script = TemplateResponder({"root": [delegate("lead"), report], "lead": [delegate("leaf"), report], "leaf": [report]})

    def respond(messages):
        if messages[1]["content"] == "leaf":
            assert lead_parked.wait(5)
            leaf_completed.set()
        return script(messages)

    provider = FakeProvider(respond)
    run = Runtime(workflow, provider, tmp_path / "interrupted", worker_limiter=limiter)
    remaining = run._wait_time_remaining

    def observe_parked_lead(worker, deadline):
        if worker.template == "lead" and isfinite(deadline):
            lead_parked.set()
            assert allow_wait_check.wait(8)
        return remaining(worker, deadline)

    monkeypatch.setattr(run, "_wait_time_remaining", observe_parked_lead)

    def occupy_other_run(messages):
        if messages[1]["content"] == "lead":
            other_owns_slot.set()
            assert release_other.wait(10)
            return report
        return delegate("lead") if not any(m["role"] == "tool" for m in messages) else report

    other = Runtime(workflow, FakeProvider(occupy_other_run), tmp_path / "other", worker_limiter=limiter)
    with ThreadPoolExecutor(max_workers=2) as roots:
        try:
            interrupted = roots.submit(run.start, "root")
            assert leaf_completed.wait(6)
            active = roots.submit(other.start, "root")
            assert other_owns_slot.wait(6)
            assert limiter.active == 1
            calls = provider.calls
            if reason == "stopped":
                run.stop_all()
            else:
                run.run_deadline = time() - 1
            allow_wait_check.set()
            interrupted.result(timeout=3)
            lead = next(w for w in run.workers.values() if w.template == "lead")
            done, = run.log.query(type="worker_done", worker_id=lead.id)
            assert done["reason"] == reason
            assert provider.calls == calls
            assert run.scheduler.stats()["running"] == run.scheduler.stats()["pending"] == 0
            assert limiter.active == 1 and not active.done()
        finally:
            allow_wait_check.set()
            release_other.set()
            run.stop_all()
    run.log.close()
    other.log.close()
    assert limiter.active == 0
