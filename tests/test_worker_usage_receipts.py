"""Exercise provider accounting through the normal Worker and compaction paths."""
import pytest

from forchat.insight_projection import empty_projection, project_event, run_view
from forchat.pricing import Price, Pricing
from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks


def workflow(directory):
    return WorkflowDef.from_dict({"name": "metered", "version": 1, "entry": "leaf",
                                 "workers": {"leaf": {"role": "Deliver.", "tools": ["report"]}}}, base_dir=directory)


def receipt_rows(runtime):
    state = empty_projection()
    events = runtime.log.query(type="worker_usage")
    for event in events:
        project_event(state, event)
    return events, run_view("metered", state)["buckets"]


def test_contract_revision_keeps_worker_tool_prefix(tmp_path):
    runtime = Runtime(workflow(tmp_path), FakeProvider([]), tmp_path)
    try:
        role = runtime.wf.workers["leaf"]
        before = runtime._tool_specs(role)
        runtime.state["contracts"] = {"new": {"version": 2}}
        assert runtime._tool_specs(role) is before
    finally:
        runtime.log.close()


def test_repair_keeps_same_tool_header_and_host_rejects_premature_pass(tmp_path):
    from forchat.primitives.runtime_resources import request_header_fingerprints
    from forchat.primitives.types import Report
    from forchat.workflows.self_repair import repair_disposition

    wf = workflow(tmp_path)
    template = wf.workers["leaf"]
    template.self_repair = True
    runtime = Runtime(wf, FakeProvider([]), tmp_path)
    try:
        worker = runtime._create_worker("leaf", "Repair.", parent=None, depth=0)
        messages = runtime._initial_messages(worker, template)
        original = request_header_fingerprints(messages, runtime._tool_specs(template, worker))
        worker.pending_repair = {"needs_passing_check": True}
        assert request_header_fingerprints(messages, runtime._tool_specs(template, worker)) == original
        candidate = Report(worker_id=worker.id, status="done", summary="fixed", verdict="PASS")
        assert repair_disposition(runtime, worker, candidate, None).startswith("错误")
        worker.pending_repair["observed_action"] = "edit_file"
        assert request_header_fingerprints(messages, runtime._tool_specs(template, worker)) == original
        assert repair_disposition(runtime, worker, candidate, None).startswith("错误")
    finally:
        runtime.log.close()


def test_command_context_omits_only_verified_command_echo():
    from forchat.primitives.tool_context import tool_context

    output = "$ node --check file.js\ncwd=app\nexit=1\nstderr:\nSyntaxError"
    command = {"name": "bash", "arguments": '{"command":"node --check file.js"}'}
    assert tool_context(command, output) == "cwd=app\nexit=1\nstderr:\nSyntaxError"
    assert tool_context({**command, "arguments": "{}"}, output) == output


def test_numbered_read_preserves_source_and_range_anchors():
    from forchat.primitives.tool_context import tool_context

    call = {"name": "read", "arguments": '{"path":"a.py"}'}
    lines = [f"    original source {n} | body\n" for n in range(31, 52)]
    tail = "\n...（共 120 行，本次显示 31-51；用 offset/limit 继续读）"
    raw = "".join(f"{n:4} | {line}" for n, line in enumerate(lines, 31)) + tail
    assert tool_context(call, raw) == "[L31–L46]\n" + "".join(lines[:16]) + "[L47–L51]\n" + "".join(lines[16:]) + tail
    raw_json = '{"text":"' + "    1 |  unmodified" * 50 + '"}'
    assert tool_context(call, raw_json) == raw_json


@pytest.mark.parametrize("details, expected", [
    ({"prompt_cache_hit_tokens": 60, "prompt_cache_miss_tokens": 24}, (60, 24, 16)),
    ({"prompt_tokens_details": {"cached_tokens": 60}}, (60, 40, 0)),
    ({"prompt_tokens_details": {"cached_tokens": 0}}, (0, 100, 0)),
    ({}, (0, 0, 100)),
])
def test_repeated_usage_receipt_reaches_budget_and_insights_once(tmp_path, details, expected):
    chunks = tool_chunks([("report", {"verdict": "PASS", "summary": "Done."})])
    usage = {"prompt_tokens": 100, "completion_tokens": 12, **details}
    chunks[-1]["usage"] = usage
    chunks.append({"usage": usage, "choices": []})
    runtime = Runtime(workflow(tmp_path), FakeProvider([chunks]), tmp_path)
    root = runtime.start("Deliver.")
    events, buckets = receipt_rows(runtime)
    assert root.status == "done"
    assert len(events) == len(buckets) == 1
    assert root.budget.spent_tokens == 112
    hit, miss, unknown = expected
    assert (root.budget.spent_cache_hit_tokens, root.budget.spent_cache_miss_tokens) == (hit, miss)
    assert events[0]["receipt"] == {"input": 100, "output": 12, "hit": hit, "miss": miss}
    assert buckets[0]["requests"] == 1 and buckets[0]["unknown"] == unknown


@pytest.mark.parametrize("summary", ["short summary", ""])
def test_compaction_accounts_for_paid_receipt_even_if_summary_is_empty(tmp_path, monkeypatch, summary):
    monkeypatch.setenv("FORCHAT_COMPACT_LLM", "1")
    usage = {"prompt_tokens": 200, "completion_tokens": 7, "prompt_tokens_details": {"cached_tokens": 120}}
    provider = FakeProvider([[{"choices": [{"delta": {"content": summary}}]},
                              {"choices": [], "usage": usage}]])
    pricing = Pricing({"fake": Price(2, 3, cache_hit_per_m=1, cache_miss_per_m=2, currency="CNY")})
    runtime = Runtime(workflow(tmp_path), provider, tmp_path, pricing=pricing)
    worker = runtime._create_worker("leaf", "Deliver.", parent=None, depth=0)
    prefix = [{"role": "system", "content": "Original policy"}, {"role": "user", "content": "old"}]
    captured = []
    def stream(messages, tools, stop):
        captured.append((messages, tools))
        return provider.stream(runtime.model, messages, tools)
    runtime.stream_factory = stream
    value, source, tokens = runtime._compact_summary(worker, prefix[1:], "digest", 3, prefix=prefix)
    messages, specs = captured[0]
    assert messages[:-1] == prefix and messages[-1]["role"] == "user"
    assert specs == runtime._tool_specs(runtime.wf.workers[worker.template], worker)
    assert (value, source) == ((summary, "llm") if summary else ("digest", "digest"))
    assert runtime.total_tokens == worker.budget.spent_tokens == tokens == 207
    events, buckets = receipt_rows(runtime)
    assert len(events) == len(buckets) == 1
    assert (events[0]["purpose"], events[0]["round"]) == ("compaction", 3)
    assert (buckets[0]["hit"], buckets[0]["miss"], buckets[0]["unknown"]) == (120, 80, 0)
    assert buckets[0]["costCny"] == pytest.approx((120 + 80*2 + 7*3) / 1_000_000)


def test_partially_metered_request_charges_remaining_input_at_standard_price():
    pricing = Pricing({"m": Price(5, 3, cache_hit_per_m=1, cache_miss_per_m=2)})
    assert pricing.cost("m", 100_000, 10_000, 70_000, 10_000) == pytest.approx(.22)


@pytest.mark.parametrize("retry", [False, True])
def test_received_usage_survives_stream_failure_and_reopening(tmp_path, retry, monkeypatch):
    class Interrupted(FakeProvider):
        def stream(self, model, messages, tools=None):
            if not self.calls:
                self.calls += 1
                receipt = {"choices": [], "usage": {"prompt_tokens": 46, "completion_tokens": 7,
                                                     "prompt_cache_hit_tokens": 40, "prompt_cache_miss_tokens": 6}}
                yield receipt
                yield receipt
                if retry:
                    raise ConnectionError("reset")
                raise RuntimeError("malformed frame")
            yield from super().stream(model, messages, tools)

    monkeypatch.setattr("forchat.primitives.runtime_worker.time.sleep", lambda delay: None)
    successful = tool_chunks([("report", {"verdict": "PASS", "summary": "Done."})])
    successful[-1]["usage"] = {"prompt_tokens": 10, "completion_tokens": 3}
    provider = Interrupted([[], successful])
    runtime = Runtime(workflow(tmp_path), provider, tmp_path)
    worker = runtime.start("Deliver.")
    assert worker.status == ("done" if retry else "failed")
    expected = 66 if retry else 53
    assert runtime.total_tokens == worker.budget.spent_tokens == expected
    events, buckets = receipt_rows(runtime)
    assert [e["receipt"]["input"] for e in events] == ([46, 10] if retry else [46])
    assert sum(bucket["requests"] for bucket in buckets) == 1 + int(retry)
    runtime.log.close()
    restored = Runtime(workflow(tmp_path), FakeProvider([]), tmp_path)
    assert restored.workers[worker.id].budget.spent_tokens == restored.total_tokens == expected
    assert len(restored.log.query(type="worker_usage")) == len(events)


def test_stop_observed_with_usage_frame_keeps_that_receipt(tmp_path):
    class Stopped(FakeProvider):
        def stream(self, model, messages, tools=None):
            runtime._stop_events["n001-leaf"].set()
            yield {"choices": [], "usage": {"prompt_tokens": 46, "completion_tokens": 7}}

    runtime = Runtime(workflow(tmp_path), Stopped([]), tmp_path)
    worker = runtime.start("Deliver.")
    receipts = runtime.log.query(type="worker_usage")
    assert worker.status == "killed"
    assert runtime.total_tokens == worker.budget.spent_tokens == 53
    assert len(receipts) == 1 and receipts[0]["receipt"]["input"] == 46


def test_receipt_over_hard_limit_prevents_retry_after_disconnect(tmp_path):
    class Interrupted(FakeProvider):
        def stream(self, model, messages, tools=None):
            self.calls += 1
            yield {"choices": [], "usage": {"prompt_tokens": 46, "completion_tokens": 7}}
            raise ConnectionError("reset")

    definition = workflow(tmp_path)
    definition.workers["leaf"].budget.hard_tokens = 50
    provider = Interrupted([])
    runtime = Runtime(definition, provider, tmp_path)
    worker = runtime.start("Deliver.")
    assert worker.status == "failed" and provider.calls == 1
    assert runtime.total_tokens == 53
    assert runtime.log.query(type="worker_done")[0]["reason"] == "budget_hard"
    assert not runtime.log.query(type="worker_transient_retry")


def test_report_sums_the_rates_charged_each_turn_even_if_the_peak_ends(tmp_path, monkeypatch):
    price = Pricing({"metered": Price(2, 8, cache_hit_per_m=.04, cache_miss_per_m=2,
                                     currency="CNY", offpeak_multiplier=.5)})
    turns = [tool_chunks([("read", {"path": "seed"})]),
             tool_chunks([("report", {"summary": "done", "verdict": "PASS"})])]
    for turn in turns:
        turn[-1]["usage"] = dict(prompt_tokens=1000, completion_tokens=50, prompt_cache_hit_tokens=900,
                                 prompt_cache_miss_tokens=100)
    requests = iter(turns)
    peak = [True]

    def respond(messages):
        data = next(requests)
        peak[0] = data is turns[0]
        return data

    monkeypatch.setattr(price, "is_peak", lambda at=None: peak[0])
    definition = workflow(tmp_path)
    definition.workers["leaf"].tools.append("read")
    rt = Runtime(definition, FakeProvider(respond), tmp_path, pricing=price, model="metered",
                 external_tools={"read": ({"type": "function", "function": {"name": "read"}}, lambda _: "file")})
    try:
        root = rt.start("Read and deliver.")
        assert root.report.verdict == "PASS"
        assert rt.total_cost_usd == pytest.approx(.000954)
        assert root.report.cost_usd == pytest.approx(.000954)
        assert rt.log.query(type="report")[-1]["report"]["cost_usd"] == pytest.approx(.000954)
    finally:
        rt.log.close()
