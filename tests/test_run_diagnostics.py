"""Run the journal, HTTP and template history views on the same evidence."""
from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace

import pytest
from test_desktop_authority import FLOW, WORKFLOWS, service

from forchat.insight_projection import empty_projection, project_event
from forchat.pricing import BEIJING
from forchat.primitives.scheduler import Scheduler
from forchat.run_charges import expense_ledger
from forchat.run_definition import load_definition
from forchat.run_diagnostics import diagnose
from forchat.worker_limiter import WorkerLimiter
from forchat.worker_performance import dispatch_notes, performance, template_keys


def event(kind, ts, worker="root", **kwargs):
    return {"type": kind, "ts": ts, "worker_id": worker, **kwargs}


def fold(*events):
    state = empty_projection()
    for row in events:
        project_event(state, row)
    return state


def begin(key="root", ts=10, template="root", **kwargs):
    return [
        event("worker_created", ts, key, template=template, **kwargs),
        event("worker_started", ts, key, delivery=1),
    ]


def usage(worker, ts, delivery=1, *, receipt=None, **kwargs):
    return event("worker_usage", ts, worker, delivery=delivery, model="sample", receipt=receipt, **kwargs)


def end(worker="root", ts=50, result="PASS", delivery=1):
    return [
        event("worker_done", ts, worker, status="done" if result == "PASS" else "failed", delivery=delivery),
        event("report", ts, worker, report={"verdict": result}, delivery=delivery),
    ]


def test_receipts_use_weighted_input_separate_currencies_and_ignore_budget_estimates():
    state = fold(
        *begin(),
        usage("root", 12, receipt={"input": 60, "hit": 30, "miss": 30, "output": 25, "cost": 0, "currency": "CNY"}),
        usage("root", 13, purpose="compaction", receipt={"input": 40, "hit": 40, "cost": .15, "currency": "USD"}),
        event("context_compacted", 14),
        usage("root", 15, receipt={"input": 20, "output": 3}), *end(ts=16),
        event("worker_followup_requested", 17, delivery=2),
        event("worker_started", 19, delivery=2),
        usage("root", 20, delivery=2, receipt={"output": 4, "cost": .3, "currency": "CNY"}),
        usage("root", 21, delivery=2, charged_tokens=200, charged_cost=33.0), *end(ts=24, delivery=2),
        event("run_finished", 25, elapsed=15, status="done"),
    )
    final = diagnose("r", state, "done", 5000)
    worker = final["workers"][0]
    charge = final["usage"]
    assert charge == worker["usage"]
    assert charge["costs"] == {"CNY": .3, "USD": .15}
    assert charge["tokens"] == 152 and charge["hitRate"] == .7 and charge["unknown"] == 20
    assert (charge["requests"], charge["unpriced"], charge["missing"], charge["complete"]) == (4, 1, 1, False)
    first, second = worker["deliveries"]
    assert [p["name"] for p in first["phases"]] == ["first", "summary", "afterCompact"]
    assert second["phases"][0]["name"] == "followup" and second["usage"]["tokens"] == 4
    assert final["elapsed"] == 15 and worker["follows"] == 1 and worker["repairs"] == 0
    assert worker["accounted"] == 11
    unknown = diagnose("empty", fold(*begin()), "running", 28)["usage"]
    assert unknown["hitRate"] is None and unknown["costs"] == {} and not unknown["complete"]


def test_overnight_runs_use_the_receipt_day_and_preserve_incomplete_prices():
    before = datetime(2026, 12, 18, 23, 59, tzinfo=BEIJING).timestamp()
    after = datetime(2026, 12, 19, 0, 1, tzinfo=BEIJING)
    a = fold(*begin(ts=before-1),
             usage("root", before, receipt={"input": 250, "hit": 200, "cost": .21, "currency": "CNY"}),
             usage("root", after.timestamp(), receipt={"input": 100, "hit": 100, "cost": .17, "currency": "USD"}),
             usage("root", after.timestamp()+1, receipt={"output": 55}))
    row = {"hours": a["buckets"], "project_id": "p", "project_name": "project", "id": "sample",
           "started_at": before-1, "status": "done", "name": "run"}
    snapshot = {"runs": [row], "indexing": False, "errors": 0}
    now = expense_ledger(snapshot, "today", today=after.date())
    week = expense_ledger(snapshot, "week", today=after.date())
    assert len(now["days"]) == 1 and now["usage"]["tokens"] == 155
    assert now["usage"]["costs"] == {"USD": .17} and not now["usage"]["complete"]
    assert week["usage"]["costs"] == {"USD": .17, "CNY": .21}
    assert week["usage"]["tokens"] == 405 and len(week["days"]) == 2
    assert week["projects"][0]["usage"] == week["models"][0]["usage"] == week["usage"]


def test_live_single_wait_uses_real_slots_and_ends_on_pause_stop_and_resume():
    state = fold(
        *begin(), *begin("child", 12, "page", parent="root"),
        event("tool_call", 16, tool="wait", arguments="{'worker_ids': ['child']}", tool_call_id="i"),
        event("round_start", 17, "child", round=1),
    )
    slots = {"running": 1, "available": 3, "pending": 0}
    active = diagnose("r", state, "running", 332, capacity=slots)
    assert active["firstDispatch"] == 2 and active["peak"] == 2
    assert active["findings"][0] == {"kind": "solo", "worker": "child", "priority": 0, "target": "root",
                                      "seconds": 316, "available": 3}
    assert active["workers"][0]["currentTarget"] == "child"
    again = diagnose("r", state, "running", 333, capacity={**slots, "available": 0})
    assert all(n["kind"] != "solo" for n in again["findings"])
    assert again["workers"][0]["times"]["waiting"] == 317
    assert again["workers"][1]["times"]["model"] == 316
    for row in [
        event("pause_requested", 335), event("resume_requested", 338),
        event("round_finish", 340, "child", round=1), *end("child", 342),
        event("tool_result", 345, tool="wait", tool_call_id="i", action_result="passed", tool_execution="ok"),
        *end(ts=350), event("run_finished", 350, status="done"),
    ]:
        project_event(state, row)
    final = diagnose("r", state, "done", 3000)
    assert final["running"] == 0 and final["elapsed"] == 340
    assert final["workers"][0]["times"] == {"other": 11, "waiting": 326, "paused": 3}
    assert final["workers"][0]["waits"][0]["seconds"] == 329
    assert all(n["kind"] not in ("solo", "quiet", "waiting") for n in final["findings"])


def test_multi_child_wait_does_not_charge_the_merge_to_the_last_child():
    state = fold(*begin(), *begin("a", 11, "work", parent="root"), *begin("b", 12, "work", parent="root"),
                 event("tool_call", 15, tool="wait_workers", arguments={"merge": True, "worker_ids": ["a", "b"]}),
                 *end("a", 120))
    slots = {"running": 1, "available": 2, "pending": 0}
    live = diagnose("r", state, "running", 255, capacity=slots)
    assert live["workers"][0]["currentTarget"] == "b"
    assert live["findings"][0]["kind"] == "solo" and live["findings"][0]["seconds"] == 135
    for e in end("b", 275):
        project_event(state, e)
    merging = diagnose("r", state, "running", 280, capacity=slots)
    assert merging["workers"][0]["phase"] == "tools" and not merging["workers"][0]["currentTarget"]
    assert merging["workers"][0]["times"]["waiting"] == 260
    assert merging["workers"][0]["times"]["tools"] == 5
    assert not merging["workers"][0]["waits"]


def test_slot_snapshot_is_bounded_by_global_limit_without_consuming_it():
    limiter = WorkerLimiter(2)
    scheduler = Scheduler(5, limiter)
    try:
        assert limiter.acquire()
        assert scheduler.stats(capacity=True)["available"] == 1
        assert limiter.active == 1
        limiter.release()
        assert scheduler.stats(capacity=True)["available"] == 2
        assert "available" not in scheduler.stats()
    finally:
        scheduler.shutdown()


def test_tool_execution_differs_from_project_result_and_evidence_does_not_leak():
    state = fold(*begin())
    for number, (tool, outcome, action) in enumerate((
        ("bash", "ok", "expected_negative"), ("run_checks", "ok", "check_failed"),
        ("bash", "ok", "command_failed"), ("browser", "failed", "unavailable"),
        ("bash", "denied", "denied"), ("write", "invalid", "invalid"),
        ("report", "pending", "pending"),
    )):
        at = 14 + number * 2
        project_event(state, event("tool_call", at, tool=tool, tool_call_id=number,
                                   arguments={"command": "Write-Output 'never-persist-me'"}))
        project_event(state, event("tool_result", at + 1, tool=tool, tool_call_id=number,
                                   action_result=action, tool_execution=outcome, result="never-persist-me"))
    for i in range(2):
        project_event(state, event("tool_call", 30+i, tool="read", tool_call_id="overlap"))
    for i in range(2):
        project_event(state, event("tool_result", 33+i, tool="read", tool_call_id="overlap", passed=True))
    result = diagnose("r", state, "running", 40)
    tools = result["tools"]
    assert tools["paired"] == 7 and tools["unpaired"] == 4
    assert tools["successRate"] == .75 and tools["actions"]["expected_negative"] == 1
    assert tools["requestSuccessRate"] == .5 and tools["settledRequests"] == 6
    assert len(result["workers"][0]["issues"]) == 5
    assert "never-persist-me" not in json.dumps(state)


def test_same_named_template_mutation_is_not_the_same_evaluation_and_reviewer_is_not_penalized():
    spec = {"workers": {"root": {"role": "v1"}, "test": {"role": "test"}, "review": {"role": "review"}},
            "name": "project"}
    definition = SimpleNamespace(to_dict=lambda: spec)
    receipt = {"input": 19, "output": 23, "currency": "CNY", "cost": .5}
    state = fold(
        *begin(task="must not enter guidance"), usage("root", 11, receipt=receipt),
        *begin("a", 12, "test", parent="root"), *begin("b", 14, "test", parent="root"),
        usage("a", 16, receipt=receipt), usage("b", 16, receipt=receipt), *end("a", 18), *end("b", 18),
        *begin("qa", 20, "review", parent="root", dispatch_preflight={"review_parent": {"template": "root"}}),
        usage("qa", 21, receipt=receipt), *end("qa", 22, "FAIL"),
        event("worker_followup_requested", 24, "a", delivery=2, sender="root", message="独验 qa 复核后修正交互"),
        event("worker_started", 25, "a", delivery=2), usage("a", 27, delivery=2, receipt=receipt),
        *end("a", 29, delivery=2), *end(ts=35), event("run_finished", 36, status="done"),
    )
    state["templates"] = template_keys(spec)
    other = deepcopy(state)
    other["finished"] = False
    records = {"r": state, "incomplete": other}
    summary = performance(records, definition)
    root = summary["root"]
    assert root["firstReview"]["total"] == 1 and root["firstReview"]["rate"] == 0
    assert root["firstPass"]["rate"] == 1 and root["lead"]["avgPeak"] == 2
    assert root["lead"]["childPass"]["total"] == 2
    assert summary["test"]["samples"] == 2 and summary["test"]["firstReview"]["total"] == 0
    assert summary["test"]["avgCosts"][0]["amount"] == pytest.approx(.75)
    assert summary["test"]["avgRepairs"] == .5
    assert summary["review"]["reviewsReported"] == 1 and summary["review"]["finalPass"]["rate"] is None
    assert "must not enter guidance" not in str(dispatch_notes(summary))
    assert not performance(records, definition, model="unseen")
    spec["workers"]["root"]["role"] = "v2"
    assert "root" not in performance(records, definition)


def test_preflight_refusals_are_visible_without_counting_paired_diagnostics_twice():
    state = fold(*begin())
    for stamp, reason in [(12, "slice_reconciliation"), (13, "new_check")]:
        project_event(state, event("tool_rejected", stamp, delivery=1, tool="run_checks",
                                  tool_call_id=str(stamp), reason=reason,
                                  **({"before_call":True} if stamp == 13 else {})))
    for i, outcome in enumerate(("denied", "ok", "pending")):
        fields = {"tool":"run_checks", "tool_call_id":str(i), "delivery":1}
        project_event(state, event("tool_call", 14+i*3, **fields))
        if i == 0:
            project_event(state, event("tool_rejected", 15, reason="pending_delivery_commands", **fields))
        project_event(state, event("tool_result", 16+i*3, tool_execution=outcome,
                                   action_result="check_failed" if outcome == "ok" else outcome, **fields))
    totals = diagnose("r", state, "running", 25)["tools"]
    for item in (totals,totals["byTool"][0]):
        assert item["preflightRejected"] == 2 and item["paired"] == 3
        assert item["settledRequests"] == 4 and item["requestSuccessRate"] == 0.25
        assert item["successRate"] == 1 and item["actions"]["check_failed"] == 1


def test_ledger_and_diagnostics_http_isolate_projects_and_trace_retrieval(tmp_path):
    definition = load_definition(WORKFLOWS/FLOW/"workflow.json")
    a = tmp_path/".runs"/"measure"
    a.mkdir(parents=True)
    (a/"workflow.json").write_text(json.dumps(definition.to_dict()), encoding="utf8")
    call = event("tool_call", 16, tool="bash", tool_call_id="k", arguments="{'command': 'ordinary'}")
    result = event("tool_result", 17, tool="bash", tool_call_id="k", action_result="command_failed",
                   tool_execution="ok", result="nonzero", exit_code=1)
    events = [*begin(), usage("root", 12, receipt={"input": 25, "hit": 20, "miss": 5, "output": 10,
                                                  "currency": "CNY", "cost": .2}), call, result,
              *end(), event("run_finished", 52, status="done")]
    (a/"events.jsonl").write_text("".join(json.dumps(row)+"\n" for row in events), encoding="utf8")
    with service(tmp_path) as (api, manager):
        store = manager.project_tasks.sessions
        first, other = (store.create_project(n)["id"] for n in ("A", "B"))
        session = store.create("measure", first, "A", workflow_id=FLOW)
        store.attach_run(session["id"], "measure")
        stats = api("/runs/measure/diagnostics")
        assert stats["usage"]["tokens"] == 35
        assert stats["tools"]["successRate"] == 1.0
        assert api("/projects/"+first+"/expenses")["usage"]["costs"] == {"CNY": .2}
        assert api("/insights/expenses?period=all")["usage"]["costs"] == {"CNY": .2}
        api("/insights/expenses?period=unknown", expect=400)
        assert not api("/projects/"+other+"/expenses")["runs"]
        assert api("/workflows/"+FLOW+"/performance")["templates"]["root"]["samples"] == 1
        trace = api("/runs/measure/workers/root/history?view=trace&issues=1")
        assert len(trace["events"]) == 1 and "ordinary" in str(trace["events"][0]["arguments"])
        api("/runs/missing/diagnostics", expect=404)
        api("/workflows/missing/performance", expect=404)
        api("/projects/missing/expenses", expect=404)


def test_diagnostics_separates_measured_cost_reservations_and_unknown_resumed_usage(tmp_path):
    folder = tmp_path / ".runs" / "capped"
    folder.mkdir(parents=True)
    events = [*begin(), usage("root", 12, receipt={"input": 25, "hit": 20, "miss": 5, "output": 10,
                                                   "currency": "USD", "cost": .2}), *end(),
              event("run_finished", 52, status="done")]
    (folder/"events.jsonl").write_text("".join(json.dumps(row)+"\n" for row in events), encoding="utf8")
    config = {"key": "provider:model", "opening": 1.2, "limit": 10, "per_request": 2}
    (folder / "model-budget.json").write_text(json.dumps(config), encoding="utf8")
    debits = [{"op": "reserve", "id": "missing", "amount": 2},
              {"op": "settle", "id": "missing", "amount": 2},
              {"op": "reserve", "id": "unfinished", "amount": 2}]
    (folder/"model-debits.jsonl").write_text("".join(json.dumps(row)+"\n" for row in debits), encoding="utf8")
    with service(tmp_path) as (api, _):
        stats = api("/runs/capped/diagnostics")
        assert stats["usage"]["costs"] == {"USD": .2}
        assert stats["budget"] == {"limit": 10, "exposure": 5.2, "remaining": 4.8,
                                   "inFlight": 0, "unconfirmed": 5, "peak": 5.2}


def test_merge_observations_belong_to_their_owner_and_are_not_final_signoff():
    folded=fold(*begin(), *begin("branch",11,"service",parent="root"),
       *end("branch",12),
       event("merge_check_result",13,owner="branch",owner_delivery=1,check="load",
             status="check_failed",commit="a"*40,detail="private trace"),
       event("worker_followup_requested",14,"branch",delivery=2,sender="root",trigger="merge"),
       event("worker_started",15,"branch",delivery=2),
       *end("branch",16,delivery=2),
       event("merge_check_result",17,owner="branch",owner_delivery=2,check="load",
             status="passed",commit="b"*40))
    data=diagnose("id",folded,"running",18)
    worker=next(w for w in data["workers"] if w["id"]=="branch")
    assert [c["status"] for c in worker["mergeChecks"]]==["check_failed","passed"]
    assert "private trace" not in str(worker)
    assert worker["repairSources"]=={"2":"merge"} and worker["repairs"]==1
    assert data["active"] and next(w for w in data["workers"]if w["id"]=="root")["verdicts"]=={}

@pytest.mark.parametrize("early_child", [False, True])
def test_resuming_excludes_awaiting_credit_from_elapsed_and_first_dispatch(early_child):
    before = begin()
    child = begin("a", ts=13 if early_child else 2010, template="work", parent="root")
    state = fold(
        *before, *(child if early_child else []),
        event("run_finished", 110, elapsed=100, status="failed"),
        event("run_resumed", 2000, elapsed_before=100),
        event("worker_started", 2000, delivery=1),
        *([] if early_child else child),
    )
    run = diagnose("r", state, "running", 2020)
    assert run["started"] == 10 and run["observedAt"] == 2020
    assert run["elapsed"] == 120
    assert run["firstDispatch"] == (3 if early_child else 110)
    project_event(state, event("run_finished", 2025, elapsed=125, status="failed"))
    project_event(state, event("run_resumed", 5000, elapsed_before=125))
    assert diagnose("r", state, "running", 5002)["elapsed"] == 127
    project_event(state, event("run_finished", 5005, elapsed=129.9, status="done"))
    assert diagnose("r", state, "done", 6000)["elapsed"] == 129.9

def test_claimed_work_uses_the_same_scope_category_as_a_direct_handoff():
    scopes = {"acceptance_cases": [{"name": "preview", "required_image": "result.png"}]}
    state = fold(
        *begin(), *begin("direct", 12, "page", parent="root", dispatch_preflight=scopes),
        *begin("pool", 13, "page", parent="root", dispatch_preflight={"board_batch": "b"}),
        event("task_claimed", 15, "pool", work_id="root/preview", binding=scopes),
    )
    rows = state["activity"]["rows"]
    assert rows["pool"]["category"] == rows["direct"]["category"] == "visual"
    assert rows["pool"]["born"] == 13 and rows["pool"]["parent"] == "root"
    assert "result.png" not in json.dumps(state)


def test_packaging_count_uses_real_invocations_not_reuse_or_record_only_commands():
    checks = [
        (["npm", "run", "dist"], dict(reused=True)),
        ("node scripts/package.mjs 2>&1 | Select-Object -Last 6", dict(action_result="expected_negative")),
        ("npm run release:record", {}),
        (["node", "scripts/verify-release.mjs"], {}),
        (["npm", "run", "release"], {}),
        ("node scripts/package.mjs 2>&1 | Select-Object -Last 40", {}),
        (["npm", "run", "custom"], dict(delivery_command={
            "argv": ["npm", "run", "custom"], "outputs": {"release/app.zip": "a" * 64}})),
        (["node", "scripts/dist.mjs", "--help"], {}),
    ]
    state = fold(*begin())
    for i, (cmd, result) in enumerate(checks):
        project_event(state, event("tool_call", 14+i*2, tool="bash", tool_call_id=str(i), arguments={"command":cmd}))
        project_event(state, event("tool_result", 15+i*2, tool="bash", tool_call_id=str(i), tool_execution="ok",
                                   **{"action_result":"passed", **result}))
    result = diagnose("r", state, "running", 60)
    assert result["packageCount"] == 3
    assert [e["at"] for e in result["workers"][0]["packages"]] == [22,24,26]
    assert result["tools"]["paired"] == len(checks)
