"""Automatic summaries must use the same cancellable transport as a worker turn."""
from copy import deepcopy

from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks


def test_stop_inside_compaction_does_not_send_another_model_request(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_CONTEXT_MESSAGES", "3")
    monkeypatch.setenv("FORCHAT_COMPACT_LLM", "1")
    workflow = WorkflowDef.from_dict({
        "name": "compact-stop", "entry": "leaf", "version": 1,
        "workers": {"leaf": {"role": "Complete the task.", "tools": ["write_note", "report"]}},
    }, base_dir=tmp_path)
    requests = []

    def stream(messages, tools, stop):
        content = messages[-1]["content"]
        is_summary = isinstance(content, str) and content.startswith("请仅输出给下一轮的交接摘要")
        requests.append((is_summary, stop, deepcopy(messages), deepcopy(tools)))
        if len(requests) == 1:
            yield from tool_chunks([("write_note", {"key": "plan", "value": "review"})])
        elif is_summary:
            yield {"choices": [], "usage": {"prompt_tokens": 21, "completion_tokens": 2}}
            stop.set()
            raise RuntimeError("cancelled during the summary")
        else:
            yield from tool_chunks([("report", {"verdict": "PASS", "summary": "Unexpected."})])

    provider = FakeProvider([])
    runtime = Runtime(workflow, provider, tmp_path, stream_factory=stream)
    worker = runtime.start("Record the result.")
    assert worker.status == "killed"
    assert [summary for summary, *_ in requests] == [False, True]
    (_, regular_stop, regular_messages, regular_tools), (_, summary_stop, summary_messages, summary_tools) = requests
    assert regular_stop is summary_stop is runtime._stop_events[worker.id]
    assert regular_tools and summary_tools == regular_tools
    assert summary_messages[:len(regular_messages)] == regular_messages
    assert provider.calls == 0
    summary_usage = [r for r in runtime.log.query(type="worker_usage") if r.get("purpose") == "compaction"]
    assert [r["receipt"]["input"] for r in summary_usage] == [21]
