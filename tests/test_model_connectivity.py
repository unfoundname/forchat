"""Recover a missing model reply without replaying a committed Worker action."""

import threading
from copy import deepcopy

import pytest

from forchat.primitives import Runtime, WorkflowDef
from forchat.primitives.runtime_errors import RetryableModelStreamError
from forchat.providers import FakeProvider, tool_chunks


def flow(root):
    return WorkflowDef.from_dict(
        {
            "name": "online",
            "version": 1,
            "entry": "root",
            "workers": {"root": {"role": "Deliver.", "tools": ["write_fact", "report"]}},
        },
        base_dir=root,
    )


@pytest.mark.parametrize("direct", [False, True])
def test_connection_outage_longer_than_old_retry_window_preserves_delivery_and_tool_identity(
    tmp_path, monkeypatch, direct
):
    from forchat.primitives import retry_policy

    monkeypatch.setattr(retry_policy, "RETRY_DELAYS", (0.01,))
    requests = []

    def disconnected(messages, tools, stop):
        requests.append(deepcopy(messages))
        if len(requests) == 1:
            yield from tool_chunks([("write_fact", {"name": "result", "content": "retained"})])
        elif len(requests) <= 7:
            if direct:
                raise ConnectionResetError("transport closed")
            raise RetryableModelStreamError("APIConnectionError: Connection error.")
        else:
            yield from tool_chunks([("report", {"verdict": "PASS", "summary": "connected"})])

    runtime = Runtime(flow(tmp_path), FakeProvider([]), tmp_path, stream_factory=disconnected)
    try:
        worker = runtime.start("Reconnect")
        assert worker.status == "done" and worker.delivery == 1
        assert len(requests) == 8 and all(r == requests[1] for r in requests[2:])
        assert len(runtime.log.query(type="fact_written")) == 1
        assert len(runtime.log.query(type="model_disconnected")) == 1
        assert len(runtime.log.query(type="model_reconnected")) == 1
        assert not runtime.log.query(type="worker_error")
        assert all(r["round"] == 2 for r in runtime.log.query(type="worker_transient_retry"))
    finally:
        runtime.log.close()


def test_six_workers_share_one_probe_and_never_recreate_their_assignments(tmp_path, monkeypatch):
    import re
    from concurrent.futures import ThreadPoolExecutor

    from forchat.primitives import retry_policy

    monkeypatch.setattr(retry_policy, "RETRY_DELAYS", (0.08,))
    definition = WorkflowDef.from_dict(
        {
            "name": "reconnect",
            "version": 1,
            "entry": "root",
            "limits": {"max_concurrent": 8},
            "workers": {
                "root": {"role": "Lead", "tools": ["spawn_batch", "report"], "can_spawn": ["worker"]},
                "worker": {"role": "Build", "tools": ["report"]},
            },
        },
        base_dir=tmp_path,
    )
    seen, probes = set(), []
    first_wave = threading.Barrier(6)
    waiting, online = threading.Event(), threading.Event()

    def reply(messages, tools, stop):
        who = re.search(r"你的 worker id 是 (n\d+-\w+)", messages[0]["content"])[1]
        if who == "n001-root":
            if not seen:
                children = [dict(template="worker", task=f"Task {i}") for i in range(6)]
                yield from tool_chunks([("spawn_batch", {"children": children, "wait": True})])
                return
        elif who not in seen:
            seen.add(who)
            first_wave.wait(timeout=6)
            raise RetryableModelStreamError("APIConnectionError: Connection error.")
        elif not online.is_set():
            probes.append(who)
            waiting.set()
            assert online.wait(timeout=6)
        yield from tool_chunks([("report", {"verdict": "PASS", "summary": "ready"})])

    runtime = Runtime(definition, FakeProvider([]), tmp_path, stream_factory=reply)
    try:
        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(runtime.start, "Concurrent")
            try:
                assert waiting.wait(timeout=8)
                assert not online.wait(0.35)
                assert len(probes) == 1
            finally:
                online.set()
            assert task.result(timeout=8).report.verdict == "PASS"
        assert len(runtime.workers) == len(runtime.log.query(type="worker_created")) == 7
        assert len(runtime.log.query(type="model_disconnected")) == 1
        assert len(runtime.log.query(type="model_reconnected")) == 1
        assert all(w.report.verdict == "PASS" for w in runtime.workers.values())
    finally:
        online.set()
        runtime.log.close()


def test_waiting_for_network_is_interruptible_without_an_extra_request(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    sent = []
    waiting = threading.Event()

    def down(messages, tools, stop):
        sent.append(1)
        waiting.set()
        raise RetryableModelStreamError("APIConnectionError: Connection error.")

    runtime = Runtime(flow(tmp_path), FakeProvider([]), tmp_path, stream_factory=down)
    try:
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(runtime.start, "Stop")
            assert waiting.wait(3)
            runtime.force_stop("n001-root")
            worker = future.result(timeout=3)
            assert worker.status == "killed"
            assert sent == [1]
    finally:
        runtime.log.close()


def test_offline_probe_blocked_by_budget_never_announces_recovery(tmp_path, monkeypatch):
    from forchat.primitives import retry_policy
    from forchat.primitives.runtime_errors import ModelConnectionLost, ModelStreamError

    monkeypatch.setattr(retry_policy, "RETRY_DELAYS", (0.01,))
    failures = iter([ModelConnectionLost("dropped"), ModelStreamError("预算不足，未提交请求")])

    def blocked(messages, tools, stop):
        raise next(failures)

    runtime = Runtime(flow(tmp_path), FakeProvider([]), tmp_path, stream_factory=blocked)
    try:
        worker = runtime.start("Resume")
        assert worker.status == "failed"
        assert len(runtime.log.query(type="model_disconnected")) == 1
        assert "预算不足" in runtime.log.query(type="worker_error")[0]["error"]
        assert not runtime.log.query(type="model_reconnected")
    finally:
        runtime.log.close()
