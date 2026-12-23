"""A cap is shared by all calls and cannot be reset by opening another run phase."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from forchat.pricing import Price, Pricing


def account(directory):
    from forchat.run_spend import RunSpend

    pricing = Pricing(
        {"example": Price(input_per_m=1, output_per_m=2, cache_hit_per_m=0.5, cache_write_per_m=1.25)}
    )
    return RunSpend.load(directory, pricing)


def test_request_specific_reserves_survive_restart_and_short_last_request(tmp_path):
    from forchat.model_actions import output_options
    from forchat.primitives.runtime_errors import ModelConnectionLost
    from forchat.providers.deepseek import DeepSeekProvider
    from forchat.run_spend import RunSpend, budget_summary

    model = "gpt-6.2-sol"
    key = "openai:" + model
    route = SimpleNamespace(key=key, model=model, provider=DeepSeekProvider(api_key="test", protocol="openai"))
    cfg = dict(key=key, opening=0, limit=2.0, per_request=5.37288)
    (tmp_path / "model-budget.json").write_text(json.dumps(cfg), encoding="utf8")
    price = Pricing({model: Price(2, 10, cache_write_per_m=2.5, long_context_threshold=272000,
                                  long_input_multiplier=2, long_output_multiplier=1.5)})
    account = RunSpend.load(tmp_path, price)
    messages = [{"role":"user","content":"small input"}]
    limits = []

    def lost():
        limits.append(output_options.get().max_output_tokens)
        raise ModelConnectionLost("no receipt")

    with pytest.raises(ModelConnectionLost):
        list(account.run(route, lost, None, messages=messages, tools=[]))
    first = account.spent
    assert 1.28 < first < 1.30 and limits == [None]
    account = RunSpend.load(tmp_path, price)
    assert account.spent == first
    with pytest.raises(ModelConnectionLost):
        list(account.run(route, lost, None, messages=messages, tools=[]))
    assert 0 < limits[-1] < 128000 and output_options.get().max_output_tokens is None
    summary = budget_summary(tmp_path, {"active":False,"usage":{"costs":{}}})
    assert first < summary["peak"] <= 2 and summary["unconfirmed"] == account.spent


def test_actual_usage_releases_estimate_and_unsent_call_costs_nothing(tmp_path):
    from forchat.primitives.runtime_errors import ModelConnectionLost
    from forchat.providers.deepseek import DeepSeekProvider
    from forchat.run_spend import RunSpend

    model = "gpt-6.2-sol"
    route = SimpleNamespace(key="openai:" + model, model=model,
                            provider=DeepSeekProvider(api_key="test", protocol="openai"))
    pricing = Pricing({model: Price(2,10)})
    guard = RunSpend(tmp_path, pricing, {"limit":60, "opening":0, "key":route.key})

    def refused():
        error = ModelConnectionLost("handshake")
        error.not_submitted = True
        raise error

    with pytest.raises(ModelConnectionLost):
        list(guard.run(route, refused, None, messages=[]))
    assert guard.spent == 0
    list(guard.run(route, lambda: iter([{"usage":{"prompt_tokens":10, "completion_tokens":5}}]), None, messages=[]))
    assert guard.spent == pytest.approx(.00007)


def test_concurrent_debits_preserve_the_old_bound_and_unknown_receipts_on_resume(tmp_path):
    from forchat.primitives.runtime_errors import ModelStreamError

    (tmp_path / "model-budget.json").write_text(
        json.dumps(
            {
                "limit": 1.0,
                "opening": 0.70,
                "key": "openai:example",
                "per_request": 0.20,
            }
        ),
        encoding="utf8",
    )
    guard = account(tmp_path)
    target = SimpleNamespace(key="openai:example", model="example")
    started, complete = threading.Event(), threading.Event()
    calls = []

    def request():
        calls.append(1)
        started.set()
        complete.wait(timeout=3)
        yield {
            "usage": {
                "prompt_tokens": 100000,
                "completion_tokens": 1000,
                "prompt_tokens_details": {"cache_write_tokens": 100000},
            }
        }

    def attempt():
        return list(guard.run(target, request, threading.Event()))

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(attempt)
        assert started.wait(3)
        second = pool.submit(attempt)
        complete.set()
        assert first.result(timeout=3)
        with pytest.raises(ModelStreamError, match="预算"):
            second.result(timeout=3)
    assert calls == [1]
    assert account(tmp_path).spent == pytest.approx(0.827)
    with pytest.raises(ModelStreamError):
        list(account(tmp_path).run(target, request, threading.Event()))
    assert calls == [1]


def test_missing_usage_remains_reserved_and_cancel_does_not_start_a_request(tmp_path):
    from forchat.primitives.runtime_errors import ModelStreamError

    (tmp_path / "model-budget.json").write_text(
        json.dumps(
            {
                "limit": 1.0,
                "opening": 0.6,
                "key": "openai:example",
                "per_request": 0.2,
            }
        ),
        encoding="utf8",
    )
    target = SimpleNamespace(key="openai:example", model="example")
    stop = threading.Event()
    stop.set()
    guard = account(tmp_path)
    with pytest.raises(ModelStreamError):
        list(guard.run(target, lambda: pytest.fail("cancelled"), stop))
    assert guard.spent == 0.6
    stop.clear()
    with pytest.raises(ConnectionError):
        list(guard.run(target, lambda: (_ for _ in ()).throw(ConnectionError()), stop))
    assert account(tmp_path).spent == pytest.approx(0.8)
    with pytest.raises(ModelStreamError, match="模型"):
        list(guard.run(SimpleNamespace(key="other"), lambda: pytest.fail("unapproved"), stop))
