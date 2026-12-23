"""Reopen a worker conversation after operational events have filled its history window."""
import json

from forchat.run_history import worker_history, worker_history_response


def test_conversation_cursor_applies_before_delivery_window_and_keeps_equal_time_in_log_order(tmp_path):
    class Handler:
        def _json(self, status, body):
            self.status, self.body = status, body

    run = tmp_path / "example"
    run.mkdir()
    assignment = {"type": "worker_created", "worker_id": "w", "delivery": 1, "ts": 1, "required_outputs": ["old.md"]}
    later = {"type": "worker_started", "worker_id": "w", "delivery": 2, "ts": 5, "required_outputs": ["new.md"]}
    old_events = [{"type": "assistant_message", "worker_id": "w", "ts": 3, "text": str(i)} for i in range(1002)]
    future = [{"type": "assistant_message", "worker_id": "w", "ts": i + 6} for i in range(1001)]
    untimed = {"type": "assistant_message", "worker_id": "w", "text": "legacy"}
    other = {"type": "assistant_message", "worker_id": "other", "ts": 3}
    # A later journal entry may have an earlier or equal timestamp. Read the whole journal in order.
    events = [assignment, *old_events[:-1], later, *future, other, untimed, old_events[-1]]
    (run / "events.jsonl").write_text("\n".join(map(json.dumps, events))+"\n", encoding="utf-8")
    handler = Handler()
    path = "/runs/example/workers/w/history?types=worker_created,worker_started,assistant_message"
    handler.path = path + "&at=3"
    worker_history_response(handler, tmp_path, "example", "w")
    assert handler.status == 200
    assert handler.body["events"] == [assignment, *old_events[-999:]]
    handler.path = path
    worker_history_response(handler, tmp_path, "example", "w")
    assert handler.body["events"][0] == later
    assert untimed in handler.body["events"]
    for cursor in ["", "NaN", "-inf", "inf", "broken", "2&at=3"]:
        handler.path = path + "&at=" + cursor
        worker_history_response(handler, tmp_path, "example", "w")
        assert handler.status == 400


def test_worker_conversation_history_retains_saved_trace(tmp_path):
    class Handler:
        path = "/runs/example/workers/leaf/history?types=thinking,tool_call,tool_result,assistant_message"

        def _json(self, status, body):
            self.status = status
            self.body = body

    run = tmp_path / "example"
    run.mkdir()
    trace = [
        {"type": "thinking", "worker_id": "leaf", "ts": 1, "text": "检查页面"},
        {"type": "tool_call", "worker_id": "leaf", "ts": 2, "tool": "read", "arguments": {"path": "index.html"}},
        {"type": "tool_result", "worker_id": "leaf", "ts": 3, "tool": "read", "result": "文件内容"},
    ]
    noise = [
        {"type": "worker_context", "worker_id": "leaf", "ts": timestamp, "chars": 100}
        for timestamp in range(4, 224)
    ]
    reply = {"type": "assistant_message", "worker_id": "leaf", "ts": 225, "text": "检查完成"}
    for name, rows in (
        ("events.2.jsonl", trace[:1]),
        ("events.10.jsonl", trace[1:] + noise),
        ("events.jsonl", [reply]),
    ):
        (run / name).write_text("\n".join(map(json.dumps, rows)) + "\n", encoding="utf-8")

    assert len(worker_history(run, "leaf")) == 200
    handler = Handler()
    worker_history_response(handler, tmp_path, "example", "leaf")
    assert handler.status == 200
    assert handler.body == {"events": [*trace, reply]}
    assert set(path.name for path in run.iterdir()) == {"events.2.jsonl", "events.10.jsonl", "events.jsonl"}


def test_full_worker_task_at_replay_cursor(tmp_path):
    class Handler:
        def _json(self, status, body):
            self.status, self.body = status, body

    original = "逐项核对" * 130 + r"。保留字面量\n\n和 D:\notes。"
    followup = "本轮改为只核对日志。\n第二段。"
    run = tmp_path / "example"
    run.mkdir()
    events = [
        {"type": "worker_created", "worker_id": "a", "ts": 1, "task": original},
        {"type": "worker_created", "worker_id": "b", "ts": 2, "task": "另一实例的任务"},
        {"type": "worker_followup_requested", "worker_id": "a", "ts": 3, "delivery": 2, "message": followup},
        {"type": "report", "worker_id": "a", "ts": 4, "delivery": 1, "task": "迟到的旧报告"},
    ]
    (run / "events.jsonl").write_text("\n".join(map(json.dumps, events))+"\n", encoding="utf-8")
    handler = Handler()
    for at, status, task in (("0", 404, None), ("1", 200, original), ("4", 200, followup), ("nan", 400, None)):
        handler.path = f"/runs/example/workers/a/history?view=task&at={at}"
        worker_history_response(handler, tmp_path, "example", "a")
        assert handler.status == status
        if status == 200:
            assert handler.body == {"task": task, "delivery": 1 if at == "1" else 2}


def _trace_request(root, query="", status=200):
    class Handler:
        path = "/runs/example/workers/w/history?view=trace" + query

        def _json(self, status, body):
            self.status, self.body = status, body

    handler = Handler()
    worker_history_response(handler, root, "example", "w")
    assert handler.status == status
    return handler.body


def _write_journal(path, events):
    path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")


def test_worker_trace_restores_exact_tools_across_segments_and_workers(tmp_path):
    run = tmp_path / "example"
    run.mkdir()
    command = "echo " + "x" * 605
    calls, results = [], []
    for timestamp, worker, cmd, output, exit_code in [
        (1, "w", command, "first", 1), (1, "other", "echo other", "unrelated", 33),
        (2, "w", ["echo", "second"], "second", 0),
    ]:
        base = {"worker_id": worker, "ts": timestamp, "delivery": 1, "tool": "run_command"}
        rendered = cmd if isinstance(cmd, str) else " ".join(cmd)
        calls.append({**base, "type": "tool_call", "arguments": {"command": cmd}})
        results.append({**base, "type": "tool_result",
                        "result": f"$ {rendered}\ncwd=/tmp\nexit={exit_code}\nstdout:\n{output}"})
    events = [calls[0], calls[1], results[1], results[0], calls[2], results[2]]
    compact = [dict(event) for event in events]
    for event in compact:
        payload = "arguments" if event["type"] == "tool_call" else "result"
        event[payload] = str(event[payload])[:500]
    _write_journal(run / "events.2.jsonl", compact[:2])
    _write_journal(run / "events.jsonl", compact[2:])
    _write_journal(run / "tools.8.jsonl", events[:3])
    _write_journal(run / "tools.jsonl", events[3:])

    rows = _trace_request(tmp_path)["events"]
    assert [row["type"] for row in rows] == ["tool_call", "tool_result", "tool_call", "tool_result"]
    assert [row.get("exitCode") for row in rows if row["type"] == "tool_result"] == [1, 0]
    locators = [("tools.8.jsonl", 1), ("tools.jsonl", 1), ("tools.jsonl", 2), ("tools.jsonl", 3)]
    for row, original, (file, line) in zip(rows, [calls[0], results[0], calls[2], results[2]], locators):
        detail = _trace_request(tmp_path, f"&index={row['traceIndex']}")
        assert detail["fullTool"] is True
        assert detail["source"] == {"file": file, "line": line}
        field = "arguments" if original["type"] == "tool_call" else "result"
        assert detail["event"][field] == original[field]


def test_worker_trace_keeps_long_history_and_does_not_guess_exit_codes(tmp_path):
    run = tmp_path / "example"
    run.mkdir()
    base = {"worker_id": "w", "tool": "run_command"}
    events = [{**base, "ts": n, "type": "tool_result", "result": "no process receipt"}
              for n in range(1, 1003)]
    events += [
        {**base, "ts": 1003, "type": "tool_call", "arguments": {"command": "echo hello"}},
        {**base, "ts": 1004, "type": "tool_result",
         "result": "stdout:\n$ echo hello\ncwd=/tmp\nexit=0\n"},
    ]
    _write_journal(run / "events.jsonl", events)
    _write_journal(run / "tools.jsonl", events)
    rows = _trace_request(tmp_path)["events"]
    assert len(rows) == len(events)
    assert rows[0]["ts"] == 1
    assert rows[-1].get("exitCode") is None


def test_open_trace_survives_new_result_rotation_and_historical_cursor(tmp_path):
    run = tmp_path / "example"
    run.mkdir()
    common = {"worker_id": "w", "tool": "run_command"}
    call = {**common, "type": "tool_call", "ts": 2, "arguments": {"command": ["echo", "hello"]}}
    result = {**common, "type": "tool_result", "ts": 4, "result": "$ echo hello\ncwd=/tmp\nexit=0\nstdout:\nhello"}
    for stream in ["events", "tools"]:
        _write_journal(run / f"{stream}.jsonl", [call])
    [opened] = _trace_request(tmp_path)["events"]
    for stream in ["events", "tools"]:
        active = run / f"{stream}.jsonl"
        active.rename(run / f"{stream}.3.jsonl")
        _write_journal(active, [result])
    current = _trace_request(tmp_path)["events"]
    assert current[0] == opened
    assert current[1]["exitCode"] == 0
    assert _trace_request(tmp_path, f"&index={opened['traceIndex']}")["event"]["arguments"] == call["arguments"]
    assert _trace_request(tmp_path, "&at=3")["events"] == [opened]
    _trace_request(tmp_path, f"&index={current[1]['traceIndex']}&at=3", status=404)


def test_trace_links_concurrent_tools_only_when_the_invocation_is_identifiable(tmp_path):
    run = tmp_path / "example"
    run.mkdir()
    events = [
        {"type": "tool_call", "tool": "read", "arguments": {"path": "a.md"}},
        {"type": "tool_call", "tool": "glob", "arguments": {"pattern": "*.md"}},
        {"type": "tool_result", "tool": "glob", "result": "a.md"},
        {"type": "tool_result", "tool": "read", "result": "one"},
        {"type": "tool_call", "tool": "read", "arguments": {"path": "b.md"}},
        {"type": "tool_call", "tool": "read", "arguments": {"path": "c.md"}},
        {"type": "tool_result", "tool": "read", "result": "ambiguous first return"},
        {"type": "tool_result", "tool": "read", "result": "ambiguous last return"},
        {"type": "tool_call", "tool": "read", "tool_call_id": "live", "arguments": {"path": "d.md"}},
        # An explicit host skip has no invocation, even if a provider reused the same id.
        {"type": "tool_rejected", "tool": "read", "reason": "budget_hard", "tool_call_id": "live"},
        {"type": "tool_result", "tool": "read", "tool_call_id": "live", "result": "last read"},
    ]
    events = [{**item, "worker_id": "w", "delivery": 1, "ts": index} for index, item in enumerate(events, 1)]
    _write_journal(run / "events.jsonl", events)
    _write_journal(run / "tools.jsonl", [event for event in events if event["type"] != "tool_rejected"])
    rows = _trace_request(tmp_path)["events"]
    read_call, glob_call, glob_result, read_result = rows[:4]
    assert glob_result["callTraceIndex"] == glob_call["traceIndex"]
    assert read_result["callTraceIndex"] == read_call["traceIndex"]
    assert all("callTraceIndex" not in row for row in rows[6:8])
    live_call, skipped, live_result = rows[-3:]
    assert "callTraceIndex" not in skipped
    assert live_result["callTraceIndex"] == live_call["traceIndex"]
    skipped_detail = _trace_request(tmp_path, f"&index={skipped['traceIndex']}")
    assert skipped_detail["source"] == {"file": "events.jsonl", "line": 10}


def test_delivery_rejection_keeps_the_invocation_for_the_returned_receipt(tmp_path):
    run = tmp_path / "example"
    run.mkdir()
    info = {"worker_id": "w", "delivery": 1, "tool": "bash", "tool_call_id": "original"}
    events = [
        {**info, "ts": 1, "type": "tool_call", "arguments": {"command": ["npm", "test"]}},
        {**info, "ts": 2, "type": "tool_rejected", "reason": "delivery_command"},
        {**info, "ts": 3, "type": "tool_result", "passed": False, "result": "错误：主控只能原样执行已合入的 delivery_commands。"},
    ]
    _write_journal(run / "events.jsonl", events[:2])
    _write_journal(run / "tools.jsonl", events[::2])
    call, rejected = _trace_request(tmp_path)["events"]
    assert rejected["callTraceIndex"] == call["traceIndex"]
    with (run / "events.jsonl").open("a", encoding="utf8") as stream:
        stream.write(json.dumps(events[-1], ensure_ascii=False) + "\n")
    result = _trace_request(tmp_path)["events"][-1]
    assert result["callTraceIndex"] == call["traceIndex"]
    assert result["tool_execution"] == result["action_result"] == "denied"
    detail = _trace_request(tmp_path, f"&index={result['traceIndex']}")["event"]
    assert detail["tool_execution"] == detail["action_result"] == "denied"
