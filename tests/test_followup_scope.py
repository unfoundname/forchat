"""An implementation correction has a smaller local claim but cannot shrink final review."""

import shutil

import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import _case, _report, _scope, _write_and_commit
from test_requirement_plan import _specs

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")


def full_report():
    name, data = _report("media")
    data["case_results"].update(_report("distribution")[1]["case_results"])
    return name, data


def integration():
    return "run_checks", {
        "check_scope": {
            "checks": [{"name": name, "script": f"test_{name}.py"} for name in ("media", "distribution")],
            "candidate_files": ["clip.txt", "app.txt"],
        }
    }


def initial():
    return [
        _write_and_commit(
            "first",
            {
                "clip.txt": "v1",
                "app.txt": "ok",
                "test_media.py": "from pathlib import Path\nassert Path('clip.txt').read_text().startswith('v')\n",
                "test_distribution.py": "from pathlib import Path\nassert Path('app.txt').read_text()=='ok'\n",
            },
        ),
        [integration()],
        [full_report()],
    ]


def assign():
    return "dispatch", {
        "children": [
            {
                "task": "Deliver media and distribution.",
                "acceptance_cases": [_case("media"), _case("distribution")],
            }
        ],
        "wait": True,
    }


@pytest.mark.parametrize("automatic", [False, True])
def test_followup_only_reports_its_change_but_both_checks_reach_independent_review(tmp_path, automatic):
    send = (
        "send",
        {"worker_id": "n002-work", "message": "Correct media only.", "acceptance_cases": ["media"]},
    )
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [
                [assign()],
                [send],
                [("wait", {})],
                [integration()],
                [
                    (
                        "dispatch",
                        {"children": [{"template": "reviewer", "task": "Review both."}], "wait": True},
                    )
                ],
                [full_report()],
            ],
            "n002-work": [
                *initial(),
                _write_and_commit("correct", {"clip.txt": "v2"}),
                [("run_checks", {} if automatic else {"check_scope": _scope("media", "clip.txt")})],
                [_report("media")],
            ],
            "n003-reviewer": [[("run_checks", {})], [full_report()]],
        },
    )
    try:
        assert root.report.verdict == "PASS"
        worker = rt.workers["n002-work"]
        assert worker.delivery == 2 and set(worker.report.case_results) == {"media"}
        assert "acceptance_cases" in _specs(rt, root)["send"]["properties"]
        assert {c["name"] for c in worker.dispatch_preflight["acceptance_cases"]} == {
            "media",
            "distribution",
        }
        assert not rt.log.query(type="report_pending", worker_id=worker.id)
        assert rt.log.query(type="checks_result", worker_id=worker.id)[-1]["check_names"] == ["media"]
        for wid in ("n001-root", "n003-reviewer"):
            assert set(rt.workers[wid].report.case_results) == {"media", "distribution"}
            (event,) = rt.log.query(type="checks_result", worker_id=wid)
            assert set(event["check_names"]) == {"media", "distribution"}
    finally:
        rt.log.close()


def test_legacy_send_can_report_one_fresh_observation_without_claiming_an_old_package(tmp_path):
    retest = ("run_checks", {"check_scope": _scope("media", "clip.txt")})
    partial = full_report()
    partial[1]["case_results"]["distribution"] = {
        "status": "unverified",
        "observation": "Packaging belongs to the parent after merge.",
    }
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [
                [assign()],
                [("send", {"worker_id": "n002-work", "message": "Recheck media. No packaging."})],
                [("wait", {})],
                [("report", {"verdict": "FAIL", "summary": "No independent check yet."})],
            ],
            "n002-work": [
                *initial(),
                _write_and_commit("correct", {"clip.txt": "v2"}),
                [retest],
                [partial],
            ],
        },
    )
    try:
        child = rt.workers["n002-work"]
        assert child.report.verdict == "PASS"
        assert set(child.report.case_results) == {"media"}
        assert "unverified" in str(child.report.evidence)
        assert (rt.workspace.root / "clip.txt").read_text() == "v2"
        assert root.report.verdict == "FAIL" and not rt.log.query(type="report_pending", worker_id=child.id)
    finally:
        rt.log.close()


def test_delta_does_not_authorize_a_new_goal_skip_a_fresh_check_or_shrink_review(tmp_path):
    send = {"worker_id": "n002-work", "message": "Check the media input."}
    scoped = {**send, "acceptance_cases": ["media"]}
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [
                [assign()],
                [("send", {**send, "acceptance_cases": ["invented"]})],
                [("send", scoped)],
                [("wait", {})],
                [integration()],
                [
                    (
                        "dispatch",
                        {"children": [{"template": "reviewer", "task": "Review both."}], "wait": True},
                    )
                ],
                [("send", {**scoped, "worker_id": "n003-reviewer"})],
                [full_report()],
            ],
            "n002-work": [
                *initial(),
                _write_and_commit("correct", {"clip.txt": "v2"}),
                [_report("media")],
                [("run_checks", {})],
                [("report", {})],
            ],
            "n003-reviewer": [[("run_checks", {})], [_report("media")], [full_report()]],
        },
    )
    try:
        assert root.report.verdict == "PASS"
        assert len(rt.log.query(type="worker_followup_requested")) == 1
        assert rt.workers["n003-reviewer"].delivery == 1
        assert "run_checks" in rt.log.query(type="report_pending", worker_id="n002-work")[0]["missing"]
        assert "distribution" in rt.log.query(type="report_pending", worker_id="n003-reviewer")[0]["missing"]
        assert set(root.report.case_results) == {"media", "distribution"}
    finally:
        rt.log.close()


def test_followup_scope_is_fixed_before_reservation_and_not_chosen_by_the_reporter(tmp_path):
    end = ("report", {"verdict": "FAIL", "summary": "Scope probe complete."})
    rt, _ = _run(
        tmp_path,
        {
            "n001-root": [
                [assign()],
                [("send", {"worker_id": "n002-work", "message": "Check one aspect again."})],
                [("send", {"worker_id": "n002-work", "message": "Recheck media only."})],
                [("wait", {})],
                [end],
            ],
            "n002-work": [*initial(), [("run_checks", {})], [_report("distribution")], [_report("media")]],
        },
    )
    try:
        events = rt.log.query(type="worker_followup_requested")
        assert len(events) == 1 and events[0]["message"] == "Recheck media only."
        assert events[0]["scope"]["names"] == ["media"]
        worker = rt.workers["n002-work"]
        assert rt.log.query(type="checks_result", worker_id=worker.id)[-1]["check_names"] == ["media"]
        assert worker.report.verdict == "PASS" and set(worker.report.case_results) == {"media"}
        assert "media" in rt.log.query(type="report_pending", worker_id=worker.id)[0]["missing"]
        messages = [
            e["result"]
            for e in rt.log.iter_events("tools")
            if e["type"] == "tool_result" and e.get("tool") == "send"
        ]
        assert "acceptance_cases" in messages[0] and "distribution" in messages[0]
    finally:
        rt.log.close()


def test_quoted_integration_case_selects_parent_goal_without_report_inference():
    from types import SimpleNamespace

    from test_requirement_plan import _workflow

    from forchat.primitives import WorkerInstance
    from forchat.workflows.followup_scope import plan_followup

    parent = WorkerInstance(
        "parent", "root", "Test", dispatch_preflight={"acceptance_cases": [_case("导入后读回")]}
    )
    child = WorkerInstance(
        "build",
        "work",
        "Build",
        parent_id="parent",
        dispatch_preflight={
            "acceptance_cases": [_case("构建"), _case("打包")],
        },
    )
    child.report = SimpleNamespace(verdict="PASS", case_results={})
    runtime = SimpleNamespace(wf=_workflow(), workers={"parent": parent}, _root_id="parent")
    plan = plan_followup(
        runtime,
        child,
        "parent",
        None,
        '请补断言。输出 FORCHAT_INTEGRATION={"case":"导入后读回","entry":"test"}',
    )
    assert plan["names"] == ["导入后读回"]
    with pytest.raises(ValueError):
        plan_followup(runtime, child, "parent", None, "先不要验证打包，另有改动。")
    with pytest.raises(ValueError):
        plan_followup(runtime, child, "parent", None, "验证构建，同时也需要检查打包。")
    with pytest.raises(ValueError, match="原负责人.*构建.*打包|原负责人.*打包.*构建"):
        plan_followup(runtime, child, "parent", ["名字翻译错了"], "只改其中一项")
    child.dispatch_preflight["acceptance_cases"] = [_case("构建")]
    with pytest.raises(ValueError, match="省略 acceptance_cases"):
        plan_followup(runtime, child, "parent", ["rebuild"], "任务不变")
    assert plan_followup(runtime, child, "parent", None, "任务不变")["names"] == ["构建"]


def test_an_early_partial_without_any_results_can_continue_the_same_request(tmp_path):
    partial = ("report", {"verdict": "FAIL", "summary": "Awaiting the peer's contract."})
    resume = (
        "send",
        {
            "worker_id": "n002-work",
            "after_delivery": 1,
            "message": "The contract is ready. Complete the pending checks with the new data.",
        },
    )
    review = ("dispatch", {"children": [{"template": "reviewer", "task": "Verify both"}], "wait": True})
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[assign()], [resume], [("wait", {})], [integration()], [review], [full_report()]],
            "n002-work": [[partial], *initial()],
            "n003-reviewer": [[("run_checks", {})], [full_report()]],
        },
    )
    try:
        assert root.report.verdict == "PASS"
        (event,) = rt.log.query(type="worker_followup_requested")
        assert event["worker_id"] == "n002-work" and event["delivery"] == 2
        assert set(event["scope"]["names"]) == {"media", "distribution"}
        assert event["scope"]["passed"] == []
        for worker in ("n002-work", root.id, "n003-reviewer"):
            (check,) = rt.log.query(type="checks_result", worker_id=worker)
            assert set(check["check_names"]) == {"media", "distribution"}
            assert check["passed"]
    finally:
        rt.log.close()


def test_partial_continuation_cannot_expand_a_scoped_repair_or_invent_goals():
    from types import SimpleNamespace

    from test_requirement_plan import _workflow

    from forchat.primitives import WorkerInstance
    from forchat.workflows.followup_scope import plan_followup

    worker = WorkerInstance(
        "dev",
        "work",
        "Deliver",
        parent_id="root",
        dispatch_preflight={
            "acceptance_cases": [_case("a"), _case("b"), _case("c")],
            "followup_scope": {"names": ["a", "b"], "delivery": 2, "passed": []},
        },
    )
    worker.delivery = 2
    worker.report = SimpleNamespace(verdict="FAIL", case_results={})
    rt = SimpleNamespace(wf=_workflow(), workers={"dev": worker}, _root_id="root")
    assert plan_followup(rt, worker, "root", None, "Use the new contract")["names"] == ["a", "b"]
    assert plan_followup(rt, worker, "root", ["b"], "Update one check")["names"] == ["b"]
    assert plan_followup(rt, worker, "root", None, "recheck a")["names"] == ["a"]
    assert plan_followup(rt, worker, "peer", None, "Use the new contract") is None
    with pytest.raises(ValueError):
        plan_followup(rt, worker, "root", None, "recheck a and c")
    with pytest.raises(ValueError):
        plan_followup(rt, worker, "root", ["invented"], "Use the new contract")
    with pytest.raises(ValueError):
        plan_followup(rt, worker, "root", None, 'FORCHAT_INTEGRATION={"case":"invented"}')
    worker.report.case_results = {"a": {"status": "passed"}}
    with pytest.raises(ValueError):
        plan_followup(rt, worker, "root", None, "Check one aspect")
    worker.report.case_results["b"] = {"status": "unverified"}
    pending = plan_followup(rt, worker, "root", None, "The inputs are available, continue.")
    assert pending == {"delivery": 3, "names": ["b"], "passed": ["a"]}
    assert plan_followup(rt, worker, "root", ["a"], "Changed again")["names"] == ["a"]


def test_explicit_short_case_keys_resolve_uniquely_without_changing_the_frozen_names():
    from types import SimpleNamespace

    from test_requirement_plan import _workflow

    from forchat.primitives import WorkerInstance
    from forchat.workflows.followup_scope import plan_followup

    names = ["item-layout: 调整布局", "input：表单回填", "sync: 新增", "sync: 删除"]
    worker = WorkerInstance("a", "work", "Deliver", parent_id="root",
                            dispatch_preflight={"acceptance_cases":[_case(n) for n in names]})
    worker.report = SimpleNamespace(verdict="PASS", case_results={})
    rt = SimpleNamespace(wf=_workflow(), workers={"a":worker}, _root_id="root")
    scope = plan_followup(rt, worker, "root", ["item-layout", "input"], "check")
    assert scope["names"] == names[:2]
    for keys in (["item"], ["sync"], ["input", names[1]], ["new-key"]):
        with pytest.raises(ValueError, match="原需求名"):
            plan_followup(rt, worker, "root", keys, "check")


def test_live_owner_cannot_receive_a_new_scope_before_its_report(tmp_path):
    from test_shared_task_board import _close, _invoke, _publisher, _runtime

    rt = _runtime(tmp_path)
    try:
        root = _publisher(rt)
        child = rt._create_worker("work", "Read", root, 1)
        child.status = "running"
        params = {"worker_id":child.id, "message":"Inspect the output", "acceptance_cases":["read"]}
        for args in (params, {**params, "after_delivery":child.delivery}):
            message = _invoke(rt, root, "send", **args)
            assert "仍在执行" in message and "wait" in message and "progress_only" in message
        assert not rt.log.query(type="worker_followup_requested")
        assert "已发送" in _invoke(rt, root, "send", worker_id=child.id, message="The file is ready", progress_only=True)
    finally:
        _close(rt)
