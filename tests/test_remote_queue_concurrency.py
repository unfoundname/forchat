"""Remote queue fencing across overlapping lease transitions."""
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event

import pytest

from forchat.remote_queue import RemoteQueue


def test_requeue_waits_for_the_result_commit(tmp_path, monkeypatch):
    agent = RemoteQueue(tmp_path)
    coordinator = RemoteQueue(tmp_path)
    assert agent.submit("task", {"value": "original"})
    _, _, token = agent.lease("agent")
    commit_ready, allow_commit, requeue_started, requeue_finished = (Event() for _ in range(4))
    write = agent._write

    def pause_publication(path, payload):
        assert path.parent.name == "results"
        commit_ready.set()
        assert allow_commit.wait(4)
        write(path, payload)

    def requeue():
        requeue_started.set()
        try:
            return coordinator.requeue("task")
        finally:
            requeue_finished.set()

    monkeypatch.setattr(agent, "_write", pause_publication)
    with ThreadPoolExecutor(max_workers=2) as pool:
        completed = pool.submit(agent.complete, "task", "agent", token, {"status": "done"})
        try:
            assert commit_ready.wait(4)
            requeued = pool.submit(requeue)
            assert requeue_started.wait(4)
            assert not requeue_finished.wait(0.2)
        finally:
            allow_commit.set()
        assert completed.result(timeout=4)
        assert requeued.result(timeout=4) is False
    assert coordinator.result("task") == {"status": "done"}
    assert coordinator.lease("next") is None


def test_requeue_waits_until_the_lease_has_its_payload(tmp_path, monkeypatch):
    agent = RemoteQueue(tmp_path)
    coordinator = RemoteQueue(tmp_path)
    original = {"worker": {"task": "Keep the approved input"}}
    assert agent.submit("task", original)
    lease_open, allow_wrapper, requeue_started, requeue_finished = (Event() for _ in range(4))
    write = agent._write

    def pause_wrapping(path, payload):
        assert path.parent.name == "leases"
        lease_open.set()
        assert allow_wrapper.wait(4)
        write(path, payload)

    def requeue():
        requeue_started.set()
        try:
            return coordinator.requeue("task")
        finally:
            requeue_finished.set()

    monkeypatch.setattr(agent, "_write", pause_wrapping)
    with ThreadPoolExecutor(max_workers=2) as pool:
        leased = pool.submit(agent.lease, "first")
        try:
            assert lease_open.wait(4)
            requeued = pool.submit(requeue)
            assert requeue_started.wait(4)
            assert not requeue_finished.wait(0.2)
        finally:
            allow_wrapper.set()
        _, payload, old_token = leased.result(timeout=4)
        assert requeued.result(timeout=4)
    assert payload == original
    _, payload, new_token = coordinator.lease("first")  # A restarted agent can reuse its ID.
    assert payload == original and old_token != new_token
    assert not agent.complete("task", "first", old_token, {"status": "stale"})
    assert coordinator.complete("task", "first", new_token, {"status": "done"})


def test_requeue_refuses_committed_result_even_if_lease_cleanup_failed(tmp_path, monkeypatch):
    queue = RemoteQueue(tmp_path)
    assert queue.submit("task", {"value": "original"})
    _, _, token = queue.lease("agent")
    lease = tmp_path / "leases" / "task.agent.json"
    unlink = Path.unlink

    def fail_lease_removal(path, *args, **kwargs):
        if path == lease:
            raise OSError("simulated lease cleanup failure")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as failure:
        failure.setattr(Path, "unlink", fail_lease_removal)
        with pytest.raises(OSError, match="lease cleanup failure"):
            queue.complete("task", "agent", token, {"status": "done"})
    assert lease.is_file() and queue.result("task") == {"status": "done"}
    assert not queue.requeue("task")
    assert queue.lease("second") is None
    old = time.time() - 3600
    os.utime(lease, (old, old))
    assert queue.mark_suspects(timeout=60) == []


def test_previous_lease_cannot_refresh_replacement_with_same_agent_id(tmp_path):
    queue = RemoteQueue(tmp_path)
    assert queue.submit("task", {"value": "original"})
    _, _, original = queue.lease("agent")
    assert queue.requeue("task")
    _, _, replacement = queue.lease("agent")
    lease = tmp_path / "leases" / "task.agent.json"
    old = time.time() - 3600
    os.utime(lease, (old, old))
    before = lease.stat().st_mtime_ns

    assert queue.heartbeat("task", "agent", original) is False
    assert lease.stat().st_mtime_ns == before
    assert queue.mark_suspects(timeout=60) == ["task"]
    assert queue.heartbeat("task", "agent", replacement) is True
    assert lease.stat().st_mtime_ns > before


def test_suspect_clears_on_real_heartbeat_and_on_completion(tmp_path):
    queue = RemoteQueue(tmp_path)
    assert queue.submit("task", {"value": "original"})
    _, _, token = queue.lease("agent")
    lease = tmp_path / "leases" / "task.agent.json"
    old = time.time() - 3600
    os.utime(lease, (old, old))
    assert queue.mark_suspects(timeout=60) == ["task"]
    assert queue.heartbeat("task", "agent", token)
    assert queue.suspects() == []

    os.utime(lease, (old, old))
    assert queue.mark_suspects(timeout=60) == ["task"]
    assert queue.complete("task", "agent", token, {"status": "done"})
    assert queue.suspects() == []


def test_suspect_monitor_rechecks_age_under_task_lock(tmp_path, monkeypatch):
    agent = RemoteQueue(tmp_path)
    monitor = RemoteQueue(tmp_path)
    assert agent.submit("task", {"value": "original"})
    _, _, token = agent.lease("agent")
    lease = tmp_path / "leases" / "task.agent.json"
    old = time.time() - 3600
    os.utime(lease, (old, old))
    lock = monitor._task_lock

    @contextmanager
    def refresh_before_lock(task_id):
        assert agent.heartbeat(task_id, "agent", token)
        with lock(task_id):
            yield

    monkeypatch.setattr(monitor, "_task_lock", refresh_before_lock)
    assert monitor.mark_suspects(timeout=60) == []
    assert monitor.suspects() == []
