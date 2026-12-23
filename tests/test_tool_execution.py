"""The transport, the executed operation and the acceptance gate have different outcomes."""
from forchat.primitives import EventLog
from forchat.run_report import render_run_report
from forchat.run_worker_trace import worker_trace_index


def journal(folder, records):
    log = EventLog(folder)
    try:
        log.append("worker_created", worker_id="w", parent=None, template="work", ts=1)
        log.append("worker_started", worker_id="w", delivery=1, ts=2)
        for i, (tool, args, output, result) in enumerate(records):
            info = dict(worker_id="w", delivery=1, tool=tool, tool_call_id=f"q{i}")
            log.append("tool_call", **info, arguments=args, ts=3+2*i)
            log.append("tool_result", **info, result=output, **result, ts=4+2*i)
        log.append("worker_done", worker_id="w", delivery=1, status="done", ts=40)
        log.append("run_finished", ts=41, status="done")
    finally:
        log.close()


def test_legacy_negative_test_and_real_exit_are_not_failed_invocations(tmp_path):
    argv = {"command": ["npm", "test"]}
    journal(tmp_path, [
        ("bash", argv, "$ npm test\ncwd=.\nexit=1\nstdout:\nTests 1 failed",
         {"passed": False, "exit_code": 1, "expected_exit": 0}),
        ("bash", argv, "$ npm test\ncwd=.\nexit=1", {"passed": True, "expected_exit": 1, "exit_code": 1}),
        ("run_checks", {}, "验收总结果：FAIL\n- offline: FAIL(exit=1)", {}),
        ("run_checks", {}, "验收总结果：PASS", {}),
        ("report", {}, "报告已收下，尚未签收。", {}),
        ("wait", {}, "本次等待时长已到", {}),
        ("read", {"path": "blank.txt"}, "", {}),
        ("bash", argv, "错误：命令超时（>300s）", {"passed": False}),
    ])
    report = render_run_report(tmp_path)
    assert "工具执行成功率 5/6（83.3%）" in report
    assert "命令结果未达预期 1" in report and "检查未通过 1" in report
    assert "符合预期的负测 1" in report and "暂存或等待 2" in report
    trace = worker_trace_index(tmp_path, "w").response(tmp_path, "w", None, None)
    records = [r for r in trace["events"] if r["type"] == "tool_result"]
    assert records[0]["tool_execution"] == "ok" and records[0]["passed"] is False
    assert records[0]["action_result"] == "command_failed"
    assert records[1]["action_result"] == "expected_negative"
    assert records[2]["tool_execution"] == "ok" and records[2]["action_result"] == "check_failed"
    assert records[-1]["tool_execution"] == "failed"


def test_registered_tool_metadata_separates_failed_test_from_invalid_call(tmp_path):
    from test_requirement_plan import _workflow

    from forchat.isolation import workspace_scope
    from forchat.primitives import Runtime, RunWorkspace
    from forchat.providers import FakeProvider
    from forchat.tool_bridge import build

    (tmp_path / "verify.py").write_text("raise SystemExit(3)\n", encoding="utf8")
    rt = Runtime(_workflow(), FakeProvider([]), tmp_path / "run", workspace=RunWorkspace.at(tmp_path),
                 external_tools=build())
    try:
        worker = rt._create_worker("work", "Run the test", parent=None, depth=0)
        for name, args in [("bash", '{"command":["python","verify.py"]}'), ("dispatch", '{"children":[{')]:
            with workspace_scope(tmp_path):
                rt._execute_tool(worker, rt.wf.workers["work"], {"id":name, "name":name, "arguments":args}, [])
        command, bad = rt.log.query(type="tool_result")
        assert command["tool_execution"] == "ok" and command["action_result"] == "command_failed"
        output = next(e for e in rt.log.iter_events("tools") if e["type"]=="tool_result")
        assert output["value"]["exit_code"] == 3 and "stdout" in output["value"]
        assert bad["error_code"] == "invalid"
        assert command["passed"] is False
        assert bad["tool_execution"] == "invalid" and bad["tool"] == "dispatch"
        assert len(rt.log.query(type="tool_error")) == 1
        assert len(rt.log.query(type="tool_call")) == 2
        assert not rt.log.query(type="checks_result")
    finally:
        rt.log.close()


def test_read_beyond_eof_explains_empty_result_without_changing_json(tmp_path):
    import json

    from forchat.isolation import workspace_scope
    from forchat.tool_outcomes import outcome_fields
    from forchat.tools.read import read

    (tmp_path / "entry.tsx").write_text("x\n" * 153, encoding="utf8")
    with workspace_scope(tmp_path):
        msg = read("entry.tsx", offset=196, limit=20)
        structured = read("entry.tsx", offset=196, limit=20, format="json")
    assert "196" in msg and "共 153 行" in msg
    assert json.loads(structured) == {"text": "", "complete": False}
    assert outcome_fields("read", {}, {"result": msg}) == {"tool_execution": "ok", "action_result": "empty"}


def test_ordered_edits_explain_the_bad_item_and_leave_input_intact(tmp_path):
    from forchat.isolation import workspace_scope
    from forchat.tool_bridge import build
    from forchat.tools.edit_file import edit_file
    with workspace_scope(tmp_path):
        target = tmp_path/"entry.ts"
        target.write_text("unchanged")
        value = edit_file("entry.ts", edits=[{"old_string":"unchanged","new_string":"new"},
                                             {"old_string":"new","replacement":"updated"}])
        assert "edits[1]" in value and "new_string" in value and target.read_text()=="unchanged"
    items = build()["edit_file"][0]["function"]["parameters"]["properties"]["edits"]["items"]
    assert set(items["required"]) == {"old_string","new_string"} and items["additionalProperties"] is False


def test_long_read_provides_a_valid_json_page_and_precise_next_line(tmp_path):
    import json

    from forchat.isolation import workspace_scope
    from forchat.tools.read import read

    body = "".join(f"{n} " + '"测' * 110 + "\n" for n in range(115))
    (tmp_path/"page.tsx").write_text(body,encoding="utf8")
    recovered = []
    offset = 1
    with workspace_scope(tmp_path):
        while offset:
            output = read("page.tsx", offset=offset, limit=550, format="json")
            assert len(output)<=10000
            page = json.loads(output)
            recovered.append(page["text"])
            assert len(recovered) <= 6, "pagination did not advance"
            offset=page.get("next_offset")
    assert len(recovered)>1 and "".join(recovered)==body


def test_standalone_dispatch_error_and_accounted_costs_remain_visible(tmp_path):
    log = EventLog(tmp_path)
    try:
        log.append("worker_created", worker_id="w", template="root", ts=1)
        log.append("worker_started", worker_id="w", delivery=1, ts=2)
        for i, price in enumerate((.8, .4)):
            log.append("worker_usage", worker_id="w", delivery=1, model="test", ts=i+3,
                       receipt={"input":100, "hit":75, "miss":25, "output":30, "currency":"CNY", "cost":price})
        log.append("tool_error", worker_id="w", tool="dispatch", tool_call_id="bad", error="malformed", ts=6)
        log.append("tool_call", worker_id="w", tool="dispatch", tool_call_id="ok", arguments={}, ts=7)
        log.append("tool_result", worker_id="w", tool="dispatch", tool_call_id="ok", result="created", ts=8)
        log.append("worker_done", worker_id="w", status="done", ts=9)
        log.append("run_finished", ts=10, status="done")
    finally:
        log.close()
    report = render_run_report(tmp_path)
    assert "派工尝试 2 次，达成 1 次，配对外异常 1 次" in report
    assert "输入 200（命中 150，未命中 50，未知 0），输出 60" in report
    assert "逐笔累计 CNY 1.200000" in report
