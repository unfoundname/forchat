"""Same-run continuation through the public runtime and manager interfaces."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import tmpdir

from forchat.primitives import EventLog, Runtime, WorkflowDef
from forchat.primitives.worker_events import project_worker_events
from forchat.providers import FakeProvider, tool_chunks
from forchat.server import RunManager


def report(verdict, summary):
    return tool_chunks([("report", {"verdict": verdict, "summary": summary})])


def definition():
    return WorkflowDef.from_dict({
        "name": "continuation", "entry": "root",
        "limits": {"max_concurrent": 2, "shared_workspace": True, "max_total_tokens": 500000},
        "workers": {
            "root": {"role": "parent", "can_spawn": ["child"],
                     "tools": ["spawn", "send_worker", "wait_workers", "report"]},
            "child": {"role": "original owner", "tools": ["report"]},
        },
    }, base_dir=Path.cwd())


def initial(directory):
    turn = [0]

    def respond(messages):
        if "模板 child" in messages[0]["content"]:
            return report("PASS", "original child delivery")
        turn[0] += 1
        if turn[0] == 1:
            return tool_chunks([("spawn", {"template": "child", "task": "retained child input"})])
        return report("FAIL", "remaining requirement")

    runtime = Runtime(definition(), FakeProvider(respond), directory)
    runtime.save_fact("n001-root", "decision", "retained decision")
    runtime.start("original complete goal")
    return runtime


def test_continuation_preserves_root_owner_history_budget_and_sequence():
    directory = tmpdir()
    old = initial(directory)
    prior_tokens = old.total_tokens
    calls = [0]

    def respond(messages):
        text = json.dumps(messages, ensure_ascii=False)
        if "模板 child" in messages[0]["content"]:
            assert "retained child input" in text and "repair original owner" in text
            return report("PASS", "child independently repaired")
        assert "original complete goal" in text and "retained decision" in text
        calls[0] += 1
        if calls[0] == 1:
            return tool_chunks([("send_worker", {"worker_id": "n002-child", "message": "repair original owner"})])
        if calls[0] == 2:
            return tool_chunks([("wait_workers", {"worker_ids": ["n002-child"], "timeout_seconds": 5})])
        return report("PASS", "all original requirements verified")

    current = Runtime(definition(), FakeProvider(respond), directory)
    current.contract_violation_count = 4
    limit = current.max_total_tokens
    assert project_worker_events(current.log.read()).finished is not None
    root = current.auto_resume("finish remaining requirement", additional_tokens=1234)
    assert root.id == "n001-root" and root.delivery == 2 and root.status == "done"
    assert current.workers["n002-child"].delivery == 2
    assert len(current.workers) == 2 and current._seq == 2
    assert current.total_tokens > prior_tokens and current.max_total_tokens == limit + 1234
    events = current.log.read()
    assert len([e for e in events if e["type"] == "worker_created"]) == 2
    phases = [e for e in events if e["type"] == "run_finished"]
    assert len(phases) == 2 and phases[1]["elapsed"] >= phases[0]["elapsed"]
    assert len([e for e in events if e["type"] == "report" and e.get("worker_id") == root.id]) == 2
    restored = Runtime(definition(), FakeProvider([]), directory)
    assert restored.max_total_tokens == limit + 1234 and restored.total_tokens == current.total_tokens
    assert restored.contract_violation_count == 4
    restored.scheduler.shutdown()
    restored.log.close()


def test_until_complete_reuses_same_root_across_partial_reports():
    directory = tmpdir()
    initial(directory)
    replies = [report("FAIL", "first repair incomplete"), report("PASS", "now verified")]
    runtime = Runtime(definition(), FakeProvider(replies), directory)
    limit = runtime.max_total_tokens
    root = runtime.auto_resume("continue", until_complete=True, additional_tokens=1000)
    assert root.id == "n001-root" and root.delivery == 3
    assert len(runtime.workers) == 2
    assert len(runtime.log.query(type="run_finished")) == 3
    assert runtime.max_total_tokens == limit + 1000
    assert [event["additional_tokens"] for event in runtime.log.query(type="run_resumed")] == [1000, 0]


def test_automatic_repairs_share_the_wall_time_of_one_resume_request(monkeypatch, tmp_path):
    initial(tmp_path)
    clock = [time.time()]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    deadlines = []

    def repair(_messages):
        deadlines.append(runtime.run_deadline)
        clock[0] += 6
        return report("FAIL" if len(deadlines) == 1 else "PASS", "checked this delivery")

    runtime = Runtime(definition(), FakeProvider(repair), tmp_path)
    granted_deadline = clock[0] + 10
    root = runtime.auto_resume(until_complete=True, wall_seconds=10)
    assert root.status == "failed"
    assert runtime.log.query(type="worker_done", worker_id=root.id)[-1]["reason"] == "wall_clock"
    assert deadlines == [granted_deadline, granted_deadline]

    # The operator can give the same run a new explicit window after expiry.
    renewed_deadline = clock[0] + 10
    assert runtime.auto_resume(wall_seconds=10).report.verdict == "PASS"
    assert deadlines[-1] == renewed_deadline


def test_round_window_extension_keeps_original_snapshot_and_survives_restart():
    directory = tmpdir()
    workflow = WorkflowDef.from_dict({"name": "round-window", "entry": "root", "workers": {
        "root": {"role": "complete the same task", "tools": ["read_state", "report"], "max_rounds": 2}
    }}, base_dir=directory)
    Runtime(workflow, FakeProvider([report("FAIL", "not finished")]), directory).start("original goal")
    original = (directory / "workers/n001-root.jsonl").read_bytes()

    def repairs():
        return [tool_chunks([("read_state", {})]) for _ in range(4)] + [report("PASS", "verified")]

    runtime = Runtime(workflow, FakeProvider(repairs()), directory)
    root = runtime.auto_resume(round_limits={"root": 6})
    assert root.id == "n001-root" and root.delivery == 2 and root.report.verdict == "PASS"
    assert workflow.workers["root"].max_rounds == 2
    assert (directory / "workers/n001-root.jsonl").read_bytes().startswith(original)
    restored = Runtime(workflow, FakeProvider(repairs()), directory)
    assert restored.auto_resume().report.verdict == "PASS"
    assert [e["round_limits"] for e in restored.log.query(type="run_resumed")] == [{"root": 6}, {"root": 6}]


def test_round_window_grants_reject_unknown_templates_reductions_and_invalid_values():
    directory = tmpdir()
    workflow = WorkflowDef.from_dict({"name": "round-window", "entry": "root", "workers": {
        "root": {"role": "parent", "tools": ["report"], "max_rounds": 2}
    }}, base_dir=directory)
    Runtime(workflow, FakeProvider([report("FAIL", "remaining")]), directory).start("goal")
    runtime = Runtime(workflow, FakeProvider([]), directory)
    for grant in [{"unknown": 6}, {"root": 1}, {"root": 0}, {"root": True}, {"": 6}, [6]]:
        with pytest.raises(ValueError):
            runtime.auto_resume(round_limits=grant)
    assert not runtime.log.query(type="run_resumed")
    runtime.scheduler.shutdown()
    runtime.log.close()


def test_single_executor_lease_and_invalid_grants_do_not_reopen_finished_run():
    directory = tmpdir()
    initial(directory)
    runtime = Runtime(definition(), FakeProvider([]), directory)
    for kwargs in ({"additional_tokens": -1}, {"additional_tokens": True},
                   {"wall_seconds": float("inf")}, {"until_complete": "yes"}):
        with pytest.raises(ValueError):
            runtime.auto_resume(**kwargs)
    with runtime.log.execution_lock():
        with pytest.raises(RuntimeError, match="already executing"):
            runtime.auto_resume()
    assert project_worker_events(runtime.log.read()).finished is not None
    runtime.scheduler.shutdown()
    runtime.log.close()


@pytest.mark.parametrize("via_http", [False, True])
@pytest.mark.parametrize("shared", [False, True])
def test_manager_resumes_finished_run_after_manager_restart(via_http, shared):
    directory = tmpdir()
    package = directory / "workflows/continuation/workflow.json"
    package.parent.mkdir(parents=True)
    package.write_text(json.dumps({"name": "continuation", "entry": "root",
        "limits": {"shared_workspace": shared}, "workers": {
            "root": {"role": "parent", "tools": ["report"], "max_rounds": 2}}}), encoding="utf-8")
    first = RunManager(directory / "runs", directory / "workflows",
                       lambda: FakeProvider([report("FAIL", "not complete")]))
    item = first.start("continuation", "original goal")
    def wait(manager):
        end = time.time() + 5
        while time.time() < end:
            state = manager.status(item["id"])
            if not state["alive"]:
                return state
            time.sleep(.01)
        raise AssertionError("run did not finish")
    assert wait(first)["status"] == "failed"
    marker = Path(item["run_dir"]) / "workspace/retained.txt"
    marker.write_text("keep", encoding="utf-8")
    second = RunManager(directory / "runs", directory / "workflows",
                        lambda: FakeProvider([report("PASS", "complete")]))
    if via_http:
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer

        from forchat.server import _make_handler

        server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(second))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_address[1]}/runs/{item['id']}/resume"
        try:
            bad = urllib.request.Request(url, data=b'{"additional_tokens":-1}', method="POST")
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(bad)
            assert error.value.code == 400
            bad_rounds = urllib.request.Request(url, data=b'{"round_limits":{"unknown":6}}', method="POST")
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(bad_rounds)
            assert error.value.code == 400
            req = urllib.request.Request(url, data=b'{"text":"finish","additional_tokens":123,"round_limits":{"root":6}}', method="POST")
            with urllib.request.urlopen(req) as response:
                assert json.load(response)["id"] == item["id"]
        finally:
            server.shutdown()
            server.server_close()
    else:
        assert second.resume(item["id"], text="finish", additional_tokens=123, round_limits={"root": 6}) is True
    assert wait(second)["status"] == "done"
    assert marker.read_text(encoding="utf-8") == "keep"
    log = EventLog(Path(item["run_dir"]))
    assert len(log.query(type="worker_created")) == 1
    assert len(log.query(type="run_finished")) == 2
    assert log.query(type="run_resumed")[-1]["round_limits"] == {"root": 6}
    log.close()


def test_resume_cli_round_limit_arguments():
    from forchat.cli_resume import arguments

    _, goal, options = arguments([".runs/example", "continue", "--round-limit", "root=6"])
    assert goal == "continue" and options["round_limits"] == {"root": 6}
    for values in [["root=0"], ["root=true"], ["root=6", "root=8"]]:
        argv = [".runs/example"]
        for item in values:
            argv += ["--round-limit", item]
        with pytest.raises(SystemExit):
            arguments(argv)


def test_http_rejects_exhausted_worker_before_enqueueing_resume_text(tmp_path, monkeypatch):
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from forchat.server import _make_handler

    monkeypatch.delenv("FORCHAT_HARD_TOKENS", raising=False)
    monkeypatch.setenv("FORCHAT_TRIGGERS_PATH", str(tmp_path / "triggers.db"))
    package = tmp_path / "workflows/limited/workflow.json"
    package.parent.mkdir(parents=True)
    package.write_text(json.dumps({"name": "limited", "version": 1, "entry": "root", "workers": {
        "root": {"role": "Do the task.", "tools": ["read_state", "report"],
                 "budget": {"tokens": 100, "hard_tokens": 100}},
    }}), encoding="utf-8")
    chunks = tool_chunks([("read_state", {})]) + [{"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 100}}]
    manager = RunManager(tmp_path / "runs", package.parent.parent, lambda: FakeProvider([chunks]))
    started = manager.start("limited", "Check state.")
    deadline = time.monotonic() + 5
    while manager.status(started["id"])["alive"] and time.monotonic() < deadline:
        time.sleep(.01)
    log = EventLog(Path(started["run_dir"]))
    assert log.query(type="budget_hard_stop")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/runs/{started['id']}/resume"
        data = json.dumps({"text": "Make another change.", "additional_tokens": 100000}).encode()
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(urllib.request.Request(url, data=data, method="POST"), timeout=5)
        assert error.value.code == 400
        assert "hard token budget exhausted" in json.load(error.value)["error"]
        assert not log.query(type="user_steering_queued")
        assert not log.query(type="run_resumed")
        assert len(log.query(type="run_finished")) == 1
        assert not manager.status(started["id"])["alive"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        server.RequestHandlerClass.stop_triggers()
        log.close()


@pytest.mark.parametrize("paused_queue", [False, True])
def test_http_reports_when_the_pool_refuses_a_continuation(tmp_path, paused_queue):
    from http.server import ThreadingHTTPServer
    from threading import Thread
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    from forchat.server import _make_handler

    class HoldingPool:
        reject = False

        def submit(self, task):
            if self.reject:
                raise RuntimeError("executor unavailable")
            self.task = task

    root = tmp_path / "runs"
    directory = root / "original"
    directory.mkdir(parents=True)
    (directory / "workflow.json").write_text(json.dumps(definition().to_dict()), encoding="utf-8")
    initial(directory)
    pool = HoldingPool()
    provider = FakeProvider([])
    manager = RunManager(root, tmp_path / "workflows", lambda: provider, thread_pool=pool)
    if paused_queue:
        assert manager.resume(directory.name, text="only for the refused continuation") is True
        assert manager.pause(directory.name) is True
        assert manager.status(directory.name)["status"] == "paused"
    pool.reject = True
    handler = _make_handler(manager)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        payload = {} if paused_queue else {"text": "only for the refused continuation"}
        request = Request(f"http://127.0.0.1:{server.server_port}/runs/original/resume",
                          data=json.dumps(payload).encode("utf-8"))
        with pytest.raises(HTTPError) as refused:
            urlopen(request, timeout=5)
        with refused.value as response:
            assert response.code == 409
        if paused_queue:
            pool.task()  # A stale callback should remain harmless.
        events = list(EventLog.iter_existing(directory))
        accepted, = [event for event in events if event["type"] == "user_steering_queued"]
        cancelled, = [event for event in events if event["type"] == "user_steering_cancelled"]
        assert accepted["input_seq"] == cancelled["input_seq"]
        assert sum(event["type"] == "run_finished" for event in events) == 1
        assert not any(event["type"] == "run_resumed" for event in events)
        assert not manager.queue_snapshot()["queued"] and not manager.queue_snapshot()["active"]
        assert provider.calls == 0
    finally:
        server.shutdown()
        server.server_close()
        handler.stop_triggers()


def test_stop_between_phases_does_not_restart_business_failure():
    directory = tmpdir()
    initial(directory)
    provider = FakeProvider([report("FAIL", "remaining")])
    runtime = Runtime(definition(), provider, directory)
    execute = runtime._execute_phase

    def finish_and_stop(*args):
        result = execute(*args)
        runtime.stop_all()
        return result

    runtime._execute_phase = finish_and_stop
    root = runtime.auto_resume("continue", until_complete=True)
    assert provider.calls == 1 and root.delivery == 2


def test_until_complete_does_not_spin_on_provider_failure():
    directory = tmpdir()
    initial(directory)
    provider = FakeProvider([])
    runtime = Runtime(definition(), provider, directory)
    root = runtime.auto_resume("continue", until_complete=True)
    assert root.status == "failed" and provider.calls == 1


def test_manager_scoped_tools_use_bound_workspace_after_assembly():
    from forchat.policy import Policy

    directory = tmpdir()
    package = directory / "workflows/continuation/workflow.json"
    package.parent.mkdir(parents=True)
    package.write_text(json.dumps({"name": "continuation", "entry": "root",
        "limits": {"shared_workspace": True}, "workers": {
            "root": {"role": "parent", "tools": ["spawn", "report"], "can_spawn": ["child"]},
            "child": {"role": "child", "tools": ["write_file", "report"]}}}), encoding="utf-8")
    turns, called = {"root": 0, "child": 0}, []

    def respond(messages):
        system = messages[0]["content"]
        name = "child" if "模板 child" in system else "root"
        turns[name] += 1
        if turns[name] > 1:
            return report("PASS", "verified")
        if name == "root":
            return tool_chunks([("spawn", {"template": "child", "task": "write", "wait": True,
                                          "paths": ["projects/target"]})])
        workspace = system.split("workspace=", 1)[1].splitlines()[0]
        return tool_chunks([("write_file", {"path": str(Path(workspace) / "projects/target/a.txt"),
                                           "content": "ok"})])

    def write(raw):
        called.append(json.loads(raw))
        return "已写入"

    spec = {"type": "function", "function": {"name": "write_file", "parameters": {"type": "object"}}}
    manager = RunManager(directory / "runs", directory / "workflows",
        lambda: FakeProvider(respond), guard=Policy(Path.cwd()).check,
        external_tools_factory=lambda: {"write_file": (spec, write)})
    item = manager.start("continuation", "goal")
    deadline = time.time() + 5
    while manager.status(item["id"])["alive"] and time.time() < deadline:
        time.sleep(.01)
    assert len(called) == 1
    assert Path(called[0]["path"]).resolve().is_relative_to((Path(item["run_dir"]) / "workspace").resolve())


def test_scoped_workdir_can_use_project_ancestor_but_writes_stay_scoped():
    from forchat.policy import Policy

    policy = Policy(tmpdir())
    scope = ["project/src/page.tsx"]
    for cwd in ["project", str(policy.root / "project")]:
        assert policy.check("bash", json.dumps({"cwd": cwd, "command": "typecheck"}), scope) is None
    assert policy.check("bash", json.dumps({"cwd": "unrelated", "command": "x"}), scope)
    assert policy.check("write_file", json.dumps({"path": "project/other.tsx"}), scope)
    assert policy.check("bash", json.dumps({"cwd": "../escape", "command": "x"}), scope)


def test_crash_elapsed_survives_next_completed_phase_and_restart():
    directory = tmpdir()
    old = initial(directory)
    old_elapsed = old.log.query(type="run_finished")[-1]["elapsed"]
    log = EventLog(directory)
    now = time.time()
    log.append("run_resumed", root="n001-root", elapsed_before=old_elapsed, ts=now)
    log.append("worker_started", worker_id="n001-root", template="root", delivery=2, ts=now)
    log.append("worker_context", worker_id="n001-root", ts=now + 9)
    log.close()
    runtime = Runtime(definition(), FakeProvider([report("PASS", "verified")]), directory)
    assert runtime._elapsed_before >= old_elapsed + 9
    runtime.auto_resume()
    final_elapsed = runtime.log.query(type="run_finished")[-1]["elapsed"]
    restored = Runtime(definition(), FakeProvider([]), directory)
    assert abs(restored._elapsed_before - final_elapsed) < .01
    restored.scheduler.shutdown()
    restored.log.close()
