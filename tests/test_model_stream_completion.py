from copy import deepcopy

import pytest

from forchat.primitives import Runtime, WorkflowDef
from forchat.primitives.runtime_errors import IncompleteModelStream, ModelStreamError
from forchat.providers import FakeProvider, tool_chunks


@pytest.mark.parametrize("error, verdict, reason", [
    (ModelStreamError("first chunk timeout"), "FAIL", "stream_failed"),
    (IncompleteModelStream("connection reset after partial tool call"), "FAIL", "partial_stream"),
])
def test_settled_request_does_not_repeat_a_tool_or_retry_worker(tmp_path, error, verdict, reason):
    workflow = WorkflowDef.from_dict({
        "name": "completion", "version": 1, "entry": "root",
        "workers": {"root": {"role": "Deliver.", "tools": ["report"], "retries": 2}},
    }, base_dir=tmp_path)
    calls = []

    def interrupted(messages, tools, stop_event):
        calls.append(stop_event)
        if len(calls) > 2:
            raise AssertionError("an interrupted delivery was replayed")
        if isinstance(error, IncompleteModelStream):
            yield tool_chunks([("report", {"verdict": "PASS", "summary": "never committed"})])[0]
        raise error

    runtime = Runtime(workflow, FakeProvider([]), tmp_path, stream_factory=interrupted)
    worker = runtime.start("Deliver.")
    assert len(calls) == 1
    assert worker.status == "failed" and worker.report.verdict == verdict
    assert runtime.log.query(type="worker_done")[-1]["reason"] == reason
    assert not runtime.log.query(type="worker_transient_retry")
    assert not runtime.log.query(type="worker_retry")
    assert "never committed" not in worker.report.summary

    # A later explicit continuation may try again. Automatic repair must stop on the same failure.
    runtime.auto_resume(additional_tokens=100, until_complete=True)
    assert len(calls) == 2
    assert runtime.log.query(type="worker_done")[-1]["reason"] == reason
    runtime.log.close()


def test_worker_stop_during_partial_stream_is_terminal(tmp_path):
    workflow = WorkflowDef.from_dict({
        "name": "stop", "version": 1, "entry": "root",
        "workers": {"root": {"role": "Deliver.", "tools": ["report"], "retries": 2}},
    }, base_dir=tmp_path)
    calls = []

    def interrupted(messages, tools, stop_event):
        calls.append(stop_event)
        yield {"choices": [{"delta": {"content": "partial"}}]}
        stop_event.set()
        raise IncompleteModelStream("cancelled")

    runtime = Runtime(workflow, FakeProvider([]), tmp_path, stream_factory=interrupted)
    worker = runtime.start("Deliver.")
    assert worker.status == "killed" and len(calls) == 1
    assert runtime.log.query(type="worker_done")[-1]["reason"] == "stopped"
    runtime.log.close()


def test_worker_retries_disconnected_attempts_without_replaying_tool_calls(tmp_path, monkeypatch):
    from forchat.primitives.runtime_errors import (
        RetryableIncompleteModelStream,
        RetryableModelStreamError,
    )

    monkeypatch.setattr("forchat.primitives.retry_policy.RETRY_DELAYS", (0.01,))
    workflow = WorkflowDef.from_dict({
        "name": "completion", "version": 1, "entry": "root",
        "workers": {"root": {"role": "Deliver.", "tools": ["write_fact", "report"], "max_rounds": 2}},
    }, base_dir=tmp_path)
    requests = []

    def interrupted(messages, tools, stop_event):
        requests.append(deepcopy(messages))
        if len(requests) == 1:
            yield from tool_chunks([("write_fact", {"name": "candidate", "content": "Already checked"})])
        elif len(requests) == 2:
            raise RetryableModelStreamError("model request process exited before the done frame")
        elif len(requests) == 3:
            yield from tool_chunks([("report", {"verdict": "PASS", "summary": "never committed"})])[:-1]
            yield {"choices": [], "usage": {"prompt_tokens": 46, "completion_tokens": 7}}
            raise RetryableIncompleteModelStream("model request process exited before the done frame")
        else:
            yield from tool_chunks([("report", {"verdict": "PASS", "summary": "Recovered"})])

    runtime = Runtime(workflow, FakeProvider([]), tmp_path, stream_factory=interrupted)
    try:
        worker = runtime.start("Deliver.")
        assert worker.status == "done" and worker.report.summary == "Recovered"
        assert len(requests) == 4 and requests[1] == requests[2] == requests[3]
        assert any(message["role"] == "tool" and "candidate" in message["content"] for message in requests[3])
        assert [event["round"] for event in runtime.log.query(type="round_start")] == [1, 2, 2, 2]
        assert [event["attempt"] for event in runtime.log.query(type="worker_transient_retry")] == [1, 2]
        fact, = runtime.log.query(type="fact_written")
        assert fact["worker_id"] == worker.id and fact["name"] == "candidate"
        report, = runtime.log.query(type="report")
        assert report["worker_id"] == worker.id and report["report"]["summary"] == "Recovered"
        assert [event["receipt"]["input"] for event in runtime.log.query(type="worker_usage")
                if event.get("receipt") and event["receipt"].get("input")] == [46]
    finally:
        runtime.log.close()


@pytest.mark.parametrize(("stop", "status", "reason"), [
    (True, "killed", "stopped"),
    (False, "failed", "budget_hard"),
])
def test_retryable_disconnect_respects_worker_stop_and_hard_budget(tmp_path, stop, status, reason):
    from forchat.primitives.runtime_errors import RetryableIncompleteModelStream

    workflow = WorkflowDef.from_dict({
        "name": "completion", "entry": "root",
        "workers": {"root": {"role": "Deliver.", "tools": ["report"]}},
    }, base_dir=tmp_path)
    if not stop:
        workflow.workers["root"].budget.hard_tokens = 50
    attempts = []

    def interrupted(messages, tools, stop_event):
        attempts.append(stop_event)
        yield {"choices": [], "usage": {"prompt_tokens": 46, "completion_tokens": 7}}
        if stop:
            stop_event.set()
        raise RetryableIncompleteModelStream("model request process exited before the done frame")

    runtime = Runtime(workflow, FakeProvider([]), tmp_path, stream_factory=interrupted)
    try:
        worker = runtime.start("Deliver.")
        assert worker.status == status
        assert runtime.log.query(type="worker_done")[-1]["reason"] == reason
        assert len(attempts) == 1 and not runtime.log.query(type="worker_transient_retry")
        assert runtime.total_tokens == 53
    finally:
        runtime.log.close()
