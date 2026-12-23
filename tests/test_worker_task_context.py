"""The current delivery task must survive reuse, compaction and recovery."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import tmpdir
from test_worker_followup import _close, _completed_runtime, _report, _workflow

from forchat.primitives import Runtime
from forchat.providers import FakeProvider, tool_chunks


def _compact_responder(requirement):
    calls = [0]

    def respond(messages):
        calls[0] += 1
        if calls[0] <= 5:
            return tool_chunks([("read_facts", {})])
        retained = requirement in json.dumps(messages)
        return _report("new delivery verified" if retained else "forgot the current task",
                       "PASS" if retained else "FAIL")

    return respond


def test_followup_current_task_survives_compaction_and_restore():
    runtime, root, child = _completed_runtime()
    header = runtime.load_worker_state(child.id)["messages"][0]
    requirement = "repair the current contract and verify the new behavior"
    original = (runtime.dir / "workers" / f"{child.id}.jsonl").read_bytes()
    runtime.provider = FakeProvider(_compact_responder(requirement))
    runtime.compact_summarizer = lambda _messages: "The earlier installation was completed."
    try:
        with patch.dict(os.environ, {"FORCHAT_CONTEXT_MESSAGES": "6", "FORCHAT_COMPACT_LLM": "0"}):
            assert runtime.post_message(child.id, requirement, sender=root.id)
            runtime._futures[child.id].result(timeout=5)
        assert runtime.log.query(type="context_compacted", worker_id=child.id)
        assert all(batch[0] == header for batch in runtime.provider.seen)
        assert requirement in json.dumps(runtime.provider.seen[-1][1:])
        assert child.status == "done", child.report.summary
        assert child.task == requirement
        assert (runtime.dir / "workers" / f"{child.id}.jsonl").read_bytes().startswith(original)
        assert runtime.log.query(type="worker_created", worker_id=child.id)[0]["task"] == "first"
    finally:
        _close(runtime)
    restored = Runtime(_workflow(), FakeProvider([]), runtime.dir)
    try:
        assert restored.workers[child.id].task == requirement
        assert restored.load_worker_state(child.id)["messages"][0] == header
    finally:
        _close(restored)


def test_legacy_followup_restores_latest_task_without_execution_task_field():
    runtime, root, child = _completed_runtime()
    requirement = "repair legacy continuation"
    runtime.log.append("worker_followup_requested", worker_id=child.id, sender=root.id,
                       message=requirement, delivery=2)
    runtime.log.append("worker_followup_started", worker_id=child.id, delivery=2)
    runtime.log.append("worker_started", worker_id=child.id, delivery=2)
    path = runtime.dir / "workers" / f"{child.id}.jsonl"
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    for record in records:
        record.get("execution", {}).pop("task", None)
    path.write_text("\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8")
    _close(runtime)
    restored = Runtime(_workflow(), FakeProvider([]), runtime.dir)
    try:
        assert restored.workers[child.id].task == requirement
    finally:
        _close(restored)


def test_reopened_worker_keeps_published_tools_and_checks_current_grants(tmp_path):
    from copy import deepcopy

    from forchat.primitives import WorkflowDef
    from forchat.tool_bridge import build

    external = build()
    wf = WorkflowDef.from_dict({"name":"resume", "entry":"reader", "workers":{
        "reader":{"role":"Read.", "tools":["read", "report"], "explicit_tools":True},
    }}, tmp_path, known_tools=set(external))
    requests = []

    class Record(FakeProvider):
        def stream(self, model, messages, tools=None):
            requests.append(deepcopy((messages[0], tools)))
            yield from super().stream(model, messages, tools)

    first = Runtime(wf, Record([_report("Ready")]), tmp_path, external_tools=external)
    owner = first.start("Summarize.")
    _close(first)
    schema, impl = external["read"]
    changed = deepcopy(schema)
    changed["function"]["description"] = "Updated after opening the first run"
    current = {**external, "read": (changed, impl)}
    calls = [tool_chunks([("read", {"path":"private.txt"})]), _report("Not accessible", "FAIL")]
    resumed = Runtime(wf, Record(calls), tmp_path, external_tools=current,
                      guard=lambda op, raw, scope: "no longer granted" if op == "read" else None)
    try:
        resumed.resume_worker(owner.id, task="Read an additional document")
        assert len(requests) == 3 and all(request == requests[0] for request in requests)
        sent = resumed.log.query(type="round_start", worker_id=owner.id)
        assert len({(e["system_sha256"], e["tools_sha256"]) for e in sent}) == 1
        lines = (tmp_path / "workers" / f"{owner.id}.jsonl").read_text(encoding="utf8").splitlines()
        assert sum("published_tools" in json.loads(row) for row in lines) == 1
        assert resumed.log.query(type="tool_denied", worker_id=owner.id)[0]["reason"] == "no longer granted"
        assert "Read an additional document" in str(resumed.provider.seen[0][1:])
    finally:
        _close(resumed)


def test_live_parent_clarification_survives_compaction():
    runtime, root, child = _completed_runtime()
    clarification = "also verify the accepted live requirement"
    respond = _compact_responder(clarification)
    sent = [False]

    def with_update(messages):
        if not sent[0]:
            sent[0] = True
            assert runtime.post_message(child.id, clarification, sender=root.id)
        return respond(messages)

    runtime.provider = FakeProvider(with_update)
    runtime.compact_summarizer = lambda _messages: "The old work is complete."
    try:
        with patch.dict(os.environ, {"FORCHAT_CONTEXT_MESSAGES": "6", "FORCHAT_COMPACT_LLM": "0"}):
            assert runtime.post_message(child.id, "current delivery", sender=root.id)
            runtime._futures[child.id].result(timeout=5)
        assert child.status == "done", child.report.summary
    finally:
        _close(runtime)


def test_live_clarification_appends_without_replacing_the_request_prefix():
    runtime = Runtime(_workflow(), FakeProvider([]), tmpdir())
    try:
        root = runtime._create_worker("root", "parent", None, 0)
        child = runtime._create_worker("child", "first task", root, 1)
        messages = runtime._initial_messages(child, runtime.wf.workers["child"])
        original = list(messages)
        assert runtime.post_message(child.id, "also check offline mode", sender=root.id)
        runtime._inject_mailbox(child, messages)
        assert messages[:-1] == original
        assert child.last_instruction in messages[-1]["content"]
    finally:
        _close(runtime)


def test_new_contract_and_live_steering_are_appended_once(tmp_path):
    workflow = _workflow()
    workflow.workers["root"].tools += ["write_contract", "read_contracts"]
    calls = iter([
        tool_chunks([("write_contract", {"key":"items", "content":"field-alpha", "status":"frozen"})]),
        tool_chunks([("read_contracts", {})]),
        _report("recorded"),
    ])
    requests = []

    def respond(messages):
        requests.append(json.loads(json.dumps(messages)))
        if len(requests) == 1:
            assert runtime.post_message("n001-root", "also read the contract", sender="host")
        return next(calls)

    runtime = Runtime(workflow, FakeProvider(respond), tmp_path)
    try:
        assert runtime.start("Publish an interface").report.verdict == "PASS"
        first, after, final = requests
        assert after[:len(first)] == first and final[:len(after)] == after
        updates = [m["content"] for m in final[len(first):] if m["role"] == "user"]
        assert sum("also read the contract" in s for s in updates) == 1
        assert sum("field-alpha" in s for s in updates) == 1
    finally:
        _close(runtime)


def test_clarification_after_compaction_keeps_header_and_original_instruction():
    runtime = Runtime(_workflow(), FakeProvider([]), tmpdir())
    try:
        root = runtime._create_worker("root", "parent", None, 0)
        child = runtime._create_worker("child", "first task", root, 1)
        template = runtime.wf.workers[child.template]
        messages = runtime._initial_messages(child, template)
        header = messages[0].copy()
        assert runtime.post_message(child.id, "Verify retry and save the original", sender=root.id)
        runtime._inject_mailbox(child, messages)
        messages.extend({"role":"user","content":"history " * 20} for _ in range(12))
        with patch.dict(os.environ, {"FORCHAT_CONTEXT_MESSAGES":"5", "FORCHAT_COMPACT_LLM":"0"}):
            runtime._trim_context(child, messages)
        assert messages[0] == header
        assert child.last_instruction in messages[2]["content"]
        checkpoint = list(messages)
        assert runtime.post_message(child.id, "Use the revised retry condition", sender=root.id)
        runtime._inject_mailbox(child, messages)
        assert messages[:-1] == checkpoint
        assert child.last_instruction in messages[-1]["content"]
    finally:
        _close(runtime)


def test_forked_parent_history_cannot_displace_child_task_during_compaction():
    requirement = "implement only the child slice, never the parent goal"
    runtime = Runtime(_workflow(), FakeProvider(_compact_responder(requirement)), tmpdir())
    root = runtime._create_worker("root", "parent goal", None, 0)
    child = runtime._create_worker("child", requirement, root, 1)
    child.inherited_messages = [{"role": "user", "content": "the old parent assignment"}]
    runtime.compact_summarizer = lambda _messages: "The parent installation was completed."
    try:
        with patch.dict(os.environ, {"FORCHAT_CONTEXT_MESSAGES": "6", "FORCHAT_COMPACT_LLM": "0"}):
            runtime._run_child_worker(child)
        assert runtime.log.query(type="context_compacted", worker_id=child.id)
        assert child.status == "done", child.report.summary
    finally:
        _close(runtime)


def test_restart_current_task_restores_full_text():
    workflow = _workflow()
    workflow.workers["child"].tools.append("restart")
    requirement = "new long task " * 30
    runtime = Runtime(workflow, FakeProvider([
        tool_chunks([("restart", {"task": requirement})]), _report("verified new task"),
    ]), tmpdir())
    root = runtime._create_worker("root", "parent", None, 0)
    child = runtime._create_worker("child", "first task", root, 1)
    runtime._run_child_worker(child)
    assert runtime.log.query(type="worker_restarted")[0]["task"] == requirement.strip()
    _close(runtime)
    restored = Runtime(workflow, FakeProvider([]), runtime.dir)
    try:
        assert restored.workers[child.id].task == requirement.strip()
    finally:
        _close(restored)


def test_followup_input_is_rejected_instead_of_silently_truncated():
    runtime, root, child = _completed_runtime()
    try:
        for value in ["x" * 4001, {"task": "not a message string"}, True]:
            result = runtime._tool_send_worker(root, runtime.wf.workers[root.template], {
                "worker_id": child.id, "message": value,
            })
            assert result.startswith("错误"), result
        assert child.delivery == 1 and child.task == "first"
        assert not runtime.log.query(type="worker_message_queued")
    finally:
        _close(runtime)


def test_followup_preserves_prefix_when_only_the_task_changes():
    runtime, root, child = _completed_runtime()
    previous = runtime.load_worker_state(child.id)["messages"]
    runtime.provider = FakeProvider(lambda _: _report("fixed"))
    try:
        assert runtime.post_message(child.id, "verify the retry path", sender=root.id)
        runtime._futures[child.id].result(timeout=5)
        first = runtime.provider.seen[0]
        assert first[:len(previous)] == previous
        assert any(m["role"] == "user" and "verify the retry path" in m["content"]
                   for m in first[len(previous):])
        assert runtime.post_message(child.id, "verify the offline path", sender=root.id)
        runtime._futures[child.id].result(timeout=5)
        second = runtime.provider.seen[-1]
        assert second[:len(first)] == first
        assert any("verify the offline path" in str(m.get("content")) for m in second[len(first):])
    finally:
        _close(runtime)


def test_provider_receipt_triggers_compaction_below_character_estimate():
    runtime, _, child = _completed_runtime()
    try:
        runtime.wf.workers[child.template].context_tokens = 2000
        messages = [{"role": "system", "content": "policy"}, {"role": "user", "content": "task"}]
        messages.extend({"role": "user", "content": "history " * 35} for _ in range(12))
        child.last_prompt_tokens = 8500
        with patch.dict(os.environ, {"FORCHAT_CONTEXT_CHARS": "0", "FORCHAT_COMPACT_LLM": "0"}):
            runtime._trim_context(child, messages)
        assert runtime.log.query(type="context_compacted", worker_id=child.id)
        assert child.last_prompt_tokens == 0
        assert messages[1]["content"] == "task"
    finally:
        _close(runtime)
