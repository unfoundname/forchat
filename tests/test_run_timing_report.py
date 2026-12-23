import json

from forchat.primitives import EventLog
from forchat.run_report import render_run_report
from forchat.run_worker_trace import worker_trace_index
from forchat.run_workspace import RunWorkspaceIndex


def test_worker_and_timeline_show_the_same_safe_check_breakdown_and_pending_feedback(tmp_path):
    log = EventLog(tmp_path)
    try:
        log.append("worker_created", worker_id="a", template="work", ts=1)
        log.append("worker_started", worker_id="a", delivery=1, ts=2)
        log.append("checks_result", worker_id="a", delivery=1, ts=3, passed=False, items=[
            {"name": "Types", "status": "pass", "exit_code": 0, "elapsed_ms": 300, "stdout": "not for timeline"},
            {"name": "Setup", "status": "not_run", "elapsed_ms": 0, "error": "token=private-value"}])
        log.append("report_pending", worker_id="a", delivery=1, ts=4, summary="not for timeline",
                   missing="缺少当前提交对应的安装包。")
        log.append("tool_rejected", worker_id="a", delivery=1, ts=5, tool="run_checks", reason="slice_reconciliation",
                   tool_call_id="r-1", detail="整合文件发生变化")
    finally:
        log.close()
    timeline = RunWorkspaceIndex().snapshot(tmp_path)["timeline"]
    history = worker_trace_index(tmp_path, "a").response(tmp_path, "a", None, None)["events"]
    rows = {e["type"]: e for e in timeline}
    trace = {e["type"]: e for e in history}
    assert rows["checks_result"]["items"] == trace["checks_result"]["items"]
    assert rows["checks_result"]["items"][0] == {
        "name": "Types", "status": "pass", "exit_code": 0, "elapsed_ms": 300}
    assert "private-value" not in json.dumps(timeline) and "not for timeline" not in json.dumps(timeline)
    assert rows["report_pending"]["detail"] == trace["report_pending"]["detail"] == "缺少当前提交对应的安装包。"
    assert rows["tool_rejected"]["detail"] == "整合文件发生变化"
    assert rows["tool_rejected"]["tool_call_id"] == "r-1"


def test_report_separates_delivery_outcomes_from_paired_operations_and_probe_failures(tmp_path):
    log = EventLog(tmp_path)
    try:
        for wid in ("root", "a", "b"):
            log.append("worker_created", worker_id=wid, parent=None if wid == "root" else "root",
                       template="work", ts=1)
            log.append("worker_started", worker_id=wid, delivery=1, ts=2)
        for worker, call, action, args in (
            ("a", "negative", "bash", {"command": ["python", "bad.py"], "expected_exit": 1}),
            ("a", "failure", "bash", {"command": ["python", "error.py"]}),
            ("a", "read", "read", {}), ("a", "draft", "report", {}),
            ("b", "valid", "run_checks", {}), ("root", "bad", "run_checks", {}),
            ("b", "lost", "bash", {"command": ["python", "lost.py"]}),
        ):
            log.append("tool_call", worker_id=worker, delivery=1, tool_call_id=call, tool=action, arguments=args, ts=3)
        for worker, call, action, text, fields in (
            ("a", "negative", "bash", "$ python bad.py\ncwd=.\nexit=1", {"passed": True, "expected_exit": 1}),
            ("a", "failure", "bash", "$ python error.py\ncwd=.\nexit=2", {}),
            ("a", "read", "read", "1 | Traceback exit=1 错误：test example", {}),
            ("a", "draft", "report", "报告已收下，尚未签收。", {}),
            ("b", "valid", "run_checks", "验收总结果：PASS", {}),
            ("root", "bad", "run_checks", "验收总结果：FAIL", {}),
        ):
            log.append("tool_result", worker_id=worker, delivery=1, tool_call_id=call, tool=action,
                       result=text, ts=4, **fields)
        for wid, delivery, verdict in (("a", 1, "PARTIAL"), ("a", 2, "PASS"), ("b", 1, "PASS"), ("root", 1, "PASS")):
            if delivery == 2:
                log.append("worker_started", worker_id=wid, delivery=2, ts=6)
            log.append("worker_done", worker_id=wid, delivery=delivery, status="done" if verdict=="PASS" else "failed",
                       ts=7 if delivery == 2 else 5)
            log.append("report", worker_id=wid, delivery=delivery, report={"verdict": verdict}, ts=8)
        log.append("run_finished", ts=9, status="done")
    finally:
        log.close()
    report = render_run_report(tmp_path)
    assert "首轮通过 1/2" in report and "最终通过 2/2" in report and "仅一轮就完成 1/2" in report
    assert "内部 Worker 3/5" in report and "主控 0/1" in report and "全部 3/6" in report
    assert "| bash | 2 | 1 | 0 | 1 |" in report
    assert "| read | 1 | 1 | 0 | 0 |" in report
    assert "| report | 1 | 0 | 1 | 0 |" in report
    assert "未配对 1" in report


def test_worker_rows_include_all_deliveries_queue_delay_and_paired_receipts(tmp_path):
    log = EventLog(tmp_path)
    try:
        log.append("worker_created", worker_id="a", parent=None, template="root", ts=1)
        for number, start, lag in ((1, 2, 4), (2, 9, 1)):
            info = dict(worker_id="a", delivery=number)
            log.append("worker_queued", **info, ts=start)
            log.append("worker_started", **info, ts=start+lag)
            call = dict(**info, tool="read", tool_call_id="reused")
            log.append("tool_call", **call, arguments={}, ts=start+lag)
            log.append("tool_result", **call, result="错误：路径缺失" if number==1 else "ok", ts=start+lag+1)
            log.append("worker_done", **info, status="done", ts=start+lag+2)
        log.append("run_finished", ts=13, status="done")
    finally:
        log.close()
    report = render_run_report(tmp_path)
    assert "| 交付轮次 | 最长排队(s) | 工具达成/配对 |" in report
    assert "| a | root | done | 2.0 | 2 | 4.0 | 1/2 |" in report


def test_diagnostics_are_counted_as_events_without_inventing_tool_calls(tmp_path):
    log = EventLog(tmp_path)
    try:
        log.append("worker_created", worker_id="r", template="root", ts=1)
        log.append("worker_started", worker_id="r", delivery=1, ts=2)
        info = dict(worker_id="r", delivery=1, tool="run_checks", tool_call_id="a")
        log.append("tool_call", **info, arguments={}, ts=3)
        log.append("tool_rejected", **info, reason="pending_delivery_commands", ts=3)
        log.append("tool_result", **info, result="错误：等待打包", ts=4)
        log.append("tool_error", worker_id="r", tool="report", error="parse error", ts=4)
        for passed, why in ((True, None), (False, "receipt_unavailable"), (False, "check_failed"),
                            (False, "check_unavailable"), (False, None)):
            log.append("checks_result", worker_id="r", passed=passed, reason=why, ts=5)
        log.append("run_finished", ts=6, status="done")
    finally:
        log.close()
    report = render_run_report(tmp_path)
    assert "检查结果 5 批，通过 1，检查未通过 1，无法执行 1，回执无效 1，其他 1" in report
    assert "报错 1，拒绝 1" in report
    assert "全部 0/1" in report and "| report |" not in report
    assert "工具请求成功率 0/1" in report


def test_standalone_refusals_count_as_requests_without_faking_check_execution(tmp_path):
    log = EventLog(tmp_path)
    try:
        log.append("worker_created", worker_id="r", template="root", ts=1)
        log.append("worker_started", worker_id="r", delivery=1, ts=2)
        fields = dict(worker_id="r", delivery=1, tool="run_checks")
        log.append("tool_rejected", **fields, tool_call_id="a", reason="slice_reconciliation", ts=3)
        log.append("tool_call", **fields, tool_call_id="b", arguments={}, ts=4)
        log.append("tool_result", **fields, tool_call_id="b", tool_execution="ok", action_result="passed", ts=5)
        log.append("run_finished", ts=6, status="done")
    finally:
        log.close()
    report = render_run_report(tmp_path)
    assert "工具请求成功率 1/2" in report and "执行前退回的 1 次" in report
    assert "工具执行成功率 1/1" in report and "全部 1/1" in report


def test_report_pairs_legacy_rounds_and_uses_nearest_rank_for_launch_latency(tmp_path):
    log = EventLog(tmp_path)
    try:
        for n in range(1, 21):
            worker = f"worker-{n}"
            t = 100 * n
            log.append("worker_queued", worker_id=worker, ts=t)
            log.append("worker_started", worker_id=worker, ts=t + n - 1)
        for worker, when in [("a", 3000), ("b", 3001)]:
            log.append("round_start", worker_id=worker, round=1, ts=when)
        log.append("round_finish", worker_id="a", round=1, ts=3002)
        log.append("round_start", worker_id="c", round=1, ts=3002)
        log.append("round_finish", worker_id="b", round=1, ts=3003)
        log.append("round_finish", worker_id="c", round=1, ts=3004)
    finally:
        log.close()
    report = render_run_report(tmp_path)
    assert "observed model-round overlap peak: `2` (3 paired positive-duration rounds)" in report
    assert "queued-to-worker-start p95: `18000.0ms` (20 paired starts)" in report


def test_report_excludes_abandoned_rounds_and_queues_on_cancel_followup_and_resume(tmp_path):
    log = EventLog(tmp_path)
    try:
        def record(kind, worker, ts, **fields):
            log.append(kind, worker_id=worker, ts=ts, **fields)

        for worker in ("cancel", "restart", "crash", "active", "followup"):
            record("round_start", worker, 1, delivery=1, round=1)
        record("worker_stop_requested", "cancel", 2)
        record("worker_restarted", "restart", 3, delivery=1)
        record("worker_followup_requested", "followup", 3, delivery=2)
        record("round_start", "followup", 4, delivery=2, round=1)
        for worker in ("cancel", "restart", "followup"):
            record("round_finish", worker, 5, delivery=1, round=1)
        record("worker_done", "followup", 5, delivery=1)
        record("round_finish", "followup", 6, delivery=2, round=1)
        record("round_finish", "active", 7, delivery=1, round=1)
        record("worker_queued", "next", 7, delivery=1)
        log.append("run_resumed", ts=1000)
        record("round_finish", "crash", 1001, delivery=1, round=1)
        record("worker_started", "next", 1002, delivery=1)
        record("worker_queued", "retry", 1003, delivery=1)
        record("worker_started", "retry", 1033, delivery=2)
        record("worker_queued", "new", 1034, delivery=1)
        record("worker_started", "new", 1034, delivery=1)
        record("round_start", "no-finish", 1035, round=1)
    finally:
        log.close()
    report = render_run_report(tmp_path)
    assert "observed model-round overlap peak: `2` (2 paired positive-duration rounds)" in report
    assert "queued-to-worker-start p95: `0.0ms` (1 paired starts)" in report


def test_report_marks_unmeasured_old_or_incomplete_runs(tmp_path):
    log = EventLog(tmp_path)
    try:
        log.append("worker_started", worker_id="root", ts=1)
        log.append("round_start", worker_id="root", round=1, ts=2)
        log.append("round_finish", worker_id="root", round=2, ts=4)
        log.append("run_finished", status="failed", ts=5)
    finally:
        log.close()
    report = render_run_report(tmp_path)
    assert "observed model-round overlap peak: unavailable" in report
    assert "queued-to-worker-start p95: unavailable" in report
