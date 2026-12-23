"""Finished runs release journal resources while live watchers still wake on appends."""
import gc
from concurrent.futures import ThreadPoolExecutor
from threading import Semaphore
from weakref import ref

from forchat.primitives import event_bus
from forchat.primitives.store import EventLog


def test_finished_async_logs_do_not_accumulate_exit_callbacks(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_EVENT_ASYNC", "1")
    refs = []
    for i in range(8):
        log = EventLog(tmp_path / f"run-{i}")
        log.append("run_finished", status="done")
        log.close()
        refs.append(ref(log))
    del log
    gc.collect()
    assert all(reference() is None for reference in refs)


def test_publish_does_not_retain_a_runs_notification_with_no_waiter(tmp_path):
    event_bus.publish(tmp_path)
    assert str(tmp_path.resolve()) not in event_bus._CONDITIONS


def test_two_waiters_share_a_notification_and_release_it_after_use(tmp_path, monkeypatch):
    key = str(tmp_path.resolve())
    _notify_waiters(tmp_path, monkeypatch)
    assert key not in event_bus._CONDITIONS


def _notify_waiters(tmp_path, monkeypatch):
    """Keep the condition and its bound wait method alive only while observing notifications."""
    condition = event_bus._condition(tmp_path)
    wait = condition.wait
    listening = Semaphore(0)

    def announce_wait(*, timeout):
        listening.release()
        return wait(timeout)

    with monkeypatch.context() as listening_patch:
        listening_patch.setattr(condition, "wait", announce_wait)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(event_bus.wait, tmp_path, 4) for _ in range(2)]
            assert all(listening.acquire(timeout=2) for _ in futures)
            event_bus.publish(tmp_path)
            for future in futures:
                future.result(timeout=1)
