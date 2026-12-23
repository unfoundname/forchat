"""Regression tests for continuation through the actual model / tool boundary."""
from types import SimpleNamespace

import pytest

from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.providers.deepseek import DeepSeekProvider
from forchat.providers.responses import response_request


def test_transient_service_failures_do_not_exhaust_a_worker_delivery(tmp_path, monkeypatch):
    from forchat.primitives import retry_policy
    from forchat.primitives.runtime_errors import RetryableIncompleteModelStream

    monkeypatch.setattr(retry_policy, "RETRY_DELAYS", (0.01,), raising=False)
    attempts = []

    def stream(messages, tools, stop):
        attempts.append(len(messages))
        if len(attempts) <= 7:
            yield {"choices":[{"delta":{"content":"uncommitted"}}]}
            raise RetryableIncompleteModelStream("temporary gateway failure")
        yield from tool_chunks([("report", {"verdict":"PASS", "summary":"completed"})])

    wf = WorkflowDef.from_dict({"name":"restore", "entry":"root", "workers":{
        "root":{"role":"Complete.", "tools":["report"]}}}, tmp_path)
    rt = Runtime(wf, FakeProvider([]), tmp_path, stream_factory=stream)
    try:
        worker = rt.start("restore")
        assert worker.status == "done" and worker.delivery == 1
        assert len(attempts) == 8 and len(set(attempts)) == 1
        assert len(rt.log.query(type="worker_transient_retry")) == 7
        assert len(rt.log.query(type="tool_call")) == 1
    finally:
        rt.log.close()


def test_quota_or_invalid_context_with_an_incidental_number_is_not_retried():
    from forchat.primitives.retry_policy import is_transient_error

    err = RuntimeError("429 insufficient_quota")
    err.status_code = 429
    err.code = "insufficient_quota"
    assert not is_transient_error(err)
    assert not is_transient_error(ValueError("request needs 5000 more tokens"))
    assert not is_transient_error(RuntimeError("HTTP 402 balance insufficient"))
    assert is_transient_error(RuntimeError("HTTP 503"))
    assert is_transient_error(RuntimeError("rate limit exceeded"))


@pytest.mark.parametrize("declared,explicit,expected", [
    (None, None, 0), (None, 1600000, 1600000), (2048000, None, 2048000),
    (2048000, 1500000, 1500000), (65536, 1000000, 65536),
])
def test_compaction_uses_only_the_active_model_window_or_an_explicit_limit(
        tmp_path, monkeypatch, declared, explicit, expected):
    from forchat.plugin_transport import RemoteModel
    from forchat.providers.retry import RetryProvider

    for name in ("CONTEXT_MESSAGES", "CONTEXT_CHARS", "CONTEXT_TOKENS", "RESERVE_TOKENS"):
        monkeypatch.delenv("FORCHAT_" + name, raising=False)
    if explicit:
        monkeypatch.setenv("FORCHAT_CONTEXT_TOKENS", str(explicit))
    meta = {"models":["worker-model"], "id":"external"}
    if declared:
        meta["context_window"] = declared
    provider = RetryProvider(RemoteModel(None, {}, meta))
    assert provider.context_window() == declared
    wf = WorkflowDef.from_dict({"name":"windows", "entry":"root",
                                "workers":{"root":{"role":"Check", "tools":["report"]}}}, tmp_path)
    rt = Runtime(wf, FakeProvider([]), tmp_path)
    try:
        worker = rt._create_worker("root", "Check", None, 0)
        rt.worker_models = SimpleNamespace(select=lambda *_: SimpleNamespace(provider=provider, model="worker-model"))
        observed = []
        monkeypatch.setattr(rt, "_suggest_compression", lambda *args: observed.append(args[-1]))
        rt._trim_context(worker, [{"role":"user","content":"hello"}])
        assert observed == [expected * 4]
    finally:
        rt.scheduler.shutdown()
        rt.log.close()


@pytest.mark.parametrize("fragments", [False, True])
def test_output_ends_are_not_delivery_ends(tmp_path, fragments):
    requests = []

    def stream(messages, tools, stop):
        requests.append(list(messages))
        if len(requests) <= 5:
            delta = {"tool_calls": [{"index": 0, "id": "not-complete",
                     "function": {"name": "write_fact", "arguments": '{"name":"stale",'}}]} if fragments else {}
            yield {"choices": [{"delta": delta, "finish_reason": "length"}],
                   "usage": {"prompt_tokens": 100, "completion_tokens": 8192}}
            return
        yield from tool_chunks([("report", {"verdict": "PASS", "summary": "finished"})])

    wf = WorkflowDef.from_dict({"name": "test", "entry": "root", "workers": {"root": {
        "role": "Finish the task.", "max_rounds": 8, "tools": ["write_fact", "report"]}}}, tmp_path)
    rt = Runtime(wf, FakeProvider([]), tmp_path, stream_factory=stream)
    try:
        result = rt.start("deliver")
        assert result.status == "done" and result.delivery == 1
        assert len(requests) == 6 and len(rt.log.query(type="response_truncated")) == 5
        assert len(rt.log.query(type="tool_call")) == 1
        assert not rt.log.query(type="fact_written")
        assert rt.total_tokens >= 5 * 8192
    finally:
        rt.log.close()


def test_no_implicit_completion_or_cumulative_cap(tmp_path, monkeypatch):
    monkeypatch.delenv("FORCHAT_MAX_TOKENS", raising=False)
    assert "max_output_tokens" not in response_request("gpt-6.2-sol", [], [], None)
    assert response_request("gpt-6.2-sol", [], [], 70000)["max_output_tokens"] == 70000
    for protocol, field in (("deepseek", "max_tokens"), ("openai", "max_completion_tokens")):
        payload = {}
        provider = DeepSeekProvider(api_key="test", protocol=protocol)
        def capture(**params):
            payload.update(params)
            return []
        provider._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=capture)))
        list(provider.stream("deepseek-flash" if protocol=="deepseek" else "gpt-4.1", []))
        assert field not in payload
    from test_requirement_plan import _workflow
    flow = _workflow()
    assert all(t.context_tokens is None for t in flow.workers.values())
    rt = Runtime(flow, FakeProvider([]), tmp_path)
    try:
        rt._charge_total(10**13)
        assert not rt._soft_budget_exhausted()
        assert rt.resources()["tokens"]["remaining"] is None
    finally:
        rt.scheduler.shutdown()
        rt.log.close()
