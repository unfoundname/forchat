"""The built-in OpenAI route adapts modern function calls to the one Worker loop."""

from types import SimpleNamespace

import pytest

from forchat.chat_providers import get_chat_provider
from forchat.primitives.runtime_resources import provider_usage
from forchat.providers.deepseek import DeepSeekProvider


class Endpoint:
    def __init__(self, *events):
        self.events = events
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        for event in self.events:
            yield SimpleNamespace(model_dump=lambda **_: event)


def route(*events):
    provider = DeepSeekProvider(api_key="test-only", protocol="openai", base_url="https://api.openai.com/v1")
    endpoint = Endpoint(*events)
    provider._client = SimpleNamespace(responses=endpoint)
    return provider, endpoint


def final(items, status="completed"):
    return {
        "type": "response." + status,
        "response": {
            "status": status,
            "output": items,
            "usage": {
                "input_tokens": 12000,
                "input_tokens_details": {"cached_tokens": 4000, "cache_write_tokens": 7000},
                "output_tokens": 101,
            },
        },
    }


def test_openai_six_stream_preserves_calls_files_images_and_usage_without_persisting_state():
    fn = {"name": "read", "description": "read source", "parameters": {"type": "object"}}
    messages = [
        {"role": "system", "content": "stay local"},
        {"role": "user", "content": "review"},
        {"role": "assistant", "reasoning_content": "private", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "read", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "call_1", "content": "input"},
        {"role": "user", "content": [
            {"type": "text", "text": "look"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,QQ==", "detail": "low"}},
        ]},
    ]
    calls = [
        dict(type="function_call", call_id=key, name="read", arguments="{}", id="fc_" + key)
        for key in ("call_2", "call_3")
    ]
    provider, endpoint = route(
        {"type": "response.output_text.delta", "delta": "ready"},
        {"type": "response.function_call_arguments.delta", "delta": "{}"},
        final([{"type": "reasoning", "summary": []}, *calls]),
    )
    chunks = list(provider.stream("gpt-6.2-sol", messages, [{"type": "function", "function": fn}]))
    request, = endpoint.requests
    assert request["store"] is False and request["stream"] and request["model"] == "gpt-6.2-sol"
    assert "max_output_tokens" not in request
    assert request["tools"] == [{"type": "function", **fn, "strict": False}]
    assert "private" not in str(request)
    history = request["input"]
    assert history[2] == {"type": "function_call", "call_id": "call_1", "name": "read", "arguments": "{}"}
    assert history[3] == {"type": "function_call_output", "call_id": "call_1", "output": "input"}
    assert history[4]["content"] == [
        {"type": "input_text", "text": "look"},
        {"type": "input_image", "image_url": "data:image/png;base64,QQ==", "detail": "low"},
    ]
    assert messages[2]["reasoning_content"] == "private" and "strict" not in fn
    choices = [c for frame in chunks for c in frame.get("choices", [])]
    assert "".join(c["delta"].get("content", "") for c in choices) == "ready"
    observed = [x for c in choices for x in c["delta"].get("tool_calls", [])]
    assert [x["id"] for x in observed] == ["call_2", "call_3"]
    assert [x["index"] for x in observed] == [0, 1]
    assert all(x["function"]["arguments"] == "{}" for x in observed)
    assert choices[-1]["finish_reason"] == "tool_calls"
    assert provider_usage(chunks[-1]["usage"])["receipt"] == {
        "input": 12000, "output": 101, "hit": 4000, "miss": 8000, "write": 7000
    }


def test_incomplete_response_never_executes_a_partial_call():
    event = final([dict(type="function_call", call_id="call_1", name="write", arguments="{")], "incomplete")
    event["response"]["incomplete_details"] = {"reason": "max_output_tokens"}
    provider, _ = route(event)
    chunks = list(provider.stream("gpt-6.1-terra", [{"role": "user", "content": "test"}]))
    assert chunks[-1]["choices"][0]["finish_reason"] == "length"
    assert all(not c["delta"].get("tool_calls") for k in chunks for c in k["choices"])
    assert chunks[-1]["usage"]["completion_tokens"] == 101


def test_responses_errors_and_unfinished_streams_do_not_report_success():
    for sequence in ([], [{"type": "response.failed", "response": {"error": {"message": "test-only"}}}]):
        provider, _ = route(*sequence)
        with pytest.raises(RuntimeError) as exc:
            list(provider.stream("gpt-6.3-astra", [{"role": "user", "content": "hello"}]))
        assert "test-only" not in str(exc.value)


def test_http_response_failure_yields_billable_usage_but_never_partial_tools():
    provider, _ = route(
        {"type":"response.function_call_arguments.delta","delta":"partial"},
        {"type":"response.failed","response":{"error":{"code":"server_error"},
                                                "usage":{"input_tokens":150,"output_tokens":15}}},
    )
    stream = provider.stream("gpt-6.2-sol", [{"role":"user","content":"verify"}])
    first = next(stream)
    assert first["choices"]==[] and first["usage"]["completion_tokens"]==15
    with pytest.raises(ConnectionError):
        next(stream)


def test_http_explicit_rejection_never_becomes_an_offline_retry():
    provider, _ = route({"type":"error","code":"invalid_request_error"})
    with pytest.raises(RuntimeError, match="invalid_request_error") as error:
        list(provider.stream("gpt-6.2-sol", [{"role":"user","content":"test"}]))
    assert not isinstance(error.value, ConnectionError)
    assert error.value.not_submitted


def test_builtin_openai_lists_modern_models_and_preserves_configured_models():
    names = get_chat_provider({}, "openai")["models"]
    assert {"gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.3-astra", "gpt-4.1"} <= set(names)
    config = {"chat_providers": {"openai": {"models": ["gpt-4.1"]}}}
    assert get_chat_provider(config, "openai")["models"] == ["gpt-4.1"]


def test_cache_writes_are_a_subset_of_misses_and_long_context_applies_once(tmp_path):
    import json

    from forchat.pricing import Pricing

    source = tmp_path / "pricing.json"
    source.write_text(json.dumps({"models": {"gpt-6.2-sol": {
        "input_per_m": 2.0, "output_per_m": 10, "cache_hit_per_m": 0.1,
        "cache_write_per_m": 2.5, "cache_write_12h_per_m": 5.0,
        "long_context_threshold": 272000, "long_input_multiplier": 2.0, "long_output_multiplier": 1.5,
    }}}), encoding="utf8")
    table = Pricing.load(source)
    usage = provider_usage({"prompt_tokens": 12000, "completion_tokens": 101,
        "prompt_tokens_details": {"cached_tokens": 4000, "cache_write_tokens": 7000,
                                  "cache_write_tokens_details": {"ttl_12h_tokens": 2000}}})
    assert usage["receipt"]["write_12h"] == 2000
    price = table.cost("gpt-6.2-sol", 12000, 101, 4000, 8000, cache_write_tokens=7000, cache_write_12h_tokens=2000)
    assert price == pytest.approx((4000*.1 + 1000*2 + 5000*2.5 + 2000*5 + 101*10) / 1_000_000)
    assert table.cost("gpt-6.2-sol", 272000, 100, 272000, 0) == pytest.approx(0.0282)
    assert table.cost("gpt-6.2-sol", 272001, 100, 272000, 1, cache_write_tokens=1) == pytest.approx(0.055905)
