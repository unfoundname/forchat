"""Durable model charges survive a process exit before its next worker snapshot."""
import pytest

from forchat.pricing import Price, Pricing
from forchat.primitives import Runtime, WorkflowDef
from forchat.primitives.runtime_resources import provider_usage, record_round_usage
from forchat.primitives.store import EventLog
from forchat.providers import FakeProvider


@pytest.mark.parametrize("checkpoint", ["none", "before", "after", "report"])
@pytest.mark.parametrize("hard_scope", ["run", "worker"])
def test_restored_spend_is_idempotent_and_enforces_budget(tmp_path, checkpoint, hard_scope):
    limits = {"max_total_cost_usd": .00005}
    budget = {"tokens": 5000}
    if hard_scope == "run":
        limits["max_total_hard_tokens"] = 100
    else:
        budget["hard_tokens"] = 100
    workflow = WorkflowDef.from_dict({"name": "audit", "version": 1, "entry": "leaf", "limits": limits,
        "workers": {"leaf": {"role": "Deliver.", "tools": ["report"], "budget": budget}}}, base_dir=tmp_path)
    pricing = Pricing({"fake": Price(.611, .611)})
    runtime = Runtime(workflow, FakeProvider([]), tmp_path, pricing=pricing)
    worker = runtime._create_worker("leaf", "Deliver.", parent=None, depth=0)
    # Simulate a journal which has the paid charge but lacks a separate stop event.
    runtime.max_total_hard_tokens = 0
    if checkpoint == "before":
        runtime._save_worker_state(worker, [], 0, False)
    record_round_usage(runtime, worker, 1, provider_usage({"prompt_tokens": 100, "completion_tokens": 9,
                       "prompt_cache_hit_tokens": 60, "prompt_cache_miss_tokens": 40}))
    if checkpoint == "after":
        runtime._save_worker_state(worker, [], 1, False)
    elif checkpoint == "report":
        runtime.log.append("worker_done", worker_id=worker.id, status="done", budget=worker.budget.snapshot())
    events = [event["type"] for event in EventLog.iter_existing(tmp_path)]
    assert "worker_usage" in events and "budget_hard_stop" not in events
    runtime.log.close()
    expected_cost = pricing.cost("fake", 100, 9, 60, 40)
    assert round(expected_cost, 4) > expected_cost
    for _ in range(2):
        reopened = Runtime(workflow, FakeProvider([]), tmp_path, pricing=pricing)
        restored = reopened.workers[worker.id]
        assert reopened.total_tokens == restored.budget.spent_tokens == 109
        assert reopened.total_cost_usd == restored.budget.spent_cost_usd == expected_cost
        assert (restored.budget.spent_cache_hit_tokens, restored.budget.spent_cache_miss_tokens) == (60, 40)
        assert reopened._budget_tripped and reopened._worker_interrupt_reason(restored) == "budget_hard"
        assert (worker.id in reopened._hard_workers) == (hard_scope == "worker")
        assert reopened._hard_stopped == (hard_scope == "run")
        reopened.log.close()


def test_legacy_cumulative_usage_restores_without_repricing_receipts(tmp_path):
    workflow = WorkflowDef.from_dict({"name": "old", "version": 1, "entry": "leaf",
        "workers": {"leaf": {"role": "Deliver.", "tools": ["report"]}}}, base_dir=tmp_path)
    runtime = Runtime(workflow, FakeProvider([]), tmp_path)
    worker = runtime._create_worker("leaf", "Deliver.", parent=None, depth=0)
    worker.budget.charge(tokens=60, prompt_tokens=50, completion_tokens=10, cost_usd=.125)
    runtime._save_worker_state(worker, [], 1, False)
    runtime.log.append("worker_usage", worker_id=worker.id, prompt_tokens=100, completion_tokens=30,
                       cache_hit_tokens=90, cache_miss_tokens=10)
    runtime.log.close()
    restored = Runtime(workflow, FakeProvider([]), tmp_path)
    assert restored.total_tokens == 130 and restored.total_cost_usd == .125
    assert restored.workers[worker.id].budget.spent_cache_hit_tokens == 90
    restored.log.close()
