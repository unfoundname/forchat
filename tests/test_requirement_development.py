"""A requirement can start without scripts. Self-tests and signing have different obligations."""
import json
import shutil

import pytest
from test_requirement_coordinator import _legacy_delivery, _run
from test_requirement_driven import _case, _collect, _dispatch, _report, _scope, _write_and_commit
from test_requirement_plan import _specs

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")
STOP = ("report", {"verdict": "FAIL", "summary": "End of probe."})


def test_development_followup_delivers_the_repair_without_approving_a_stale_baseline(tmp_path):
    runtime, root = _run(tmp_path, {
        "n001-root": [
            [("spawn_batch", {"children": [_dispatch("load")], "wait": True})],
            [("send_worker", {"worker_id": "n002-work", "message": "再检查空文件，保留原断言。",
                              "after_delivery": 1, "check_revision": "a" * 40})],
            [("wait_workers", {"worker_ids": ["n002-work"], "merge": True})], [STOP],
        ],
        "n002-work": [[STOP], [STOP]],
    })
    try:
        child = runtime.workers["n002-work"]
        assert child.delivery == 2 and not child.dispatch_preflight.get("approved_check_commit")
        assert "check_revision" not in _specs(runtime, root)["send"]["properties"]
        replies = [r["result"] for r in runtime.log.iter_events("tools")
                   if r["type"] == "tool_result" and r["tool"] in {"send_worker", "wait_workers"}]
        assert "未批准" in replies[0] and "check_revision=" not in replies[-1]
        assert not runtime.log.query(type="slice_merged")
    finally:
        runtime.log.close()


def test_local_checks_can_be_a_subset_and_partial_feedback_needs_no_full_proof(tmp_path):
    first, second = _case("load"), _case("export")
    runtime, root = _run(tmp_path, {
        "n001-root": [[("spawn_batch", {"children": [
            {"task": "Read and export", "acceptance_cases": [first, second]}], "wait": True})],
            [("spawn_batch", {"children": [{"template": "reviewer", "task": "Try early"}]})],
            [STOP]],
        "n002-work": [
            [("write", {"path": "test_load.py", "content": "print('real self test')\n"})],
            [("run_checks", {"checks": [{"name": "load", "script": "test_load.py"}]})],
            [("report", {"verdict": "FAIL", "summary": "Only load is ready", "include_check_receipt": True,
                         "case_results": _report("load")[1]["case_results"], "unresolved": ["export"],
                         "delivery_commands": [["python", "later.py"]]})],
        ],
    })
    try:
        child = runtime.workers["n002-work"]
        runs = runtime.log.query(type="checks_result", worker_id=child.id)
        assert len(runs) == 1 and runs[0]["passed"] and runs[0]["development"]
        assert child.report.verdict == "FAIL" and child.report.summary == "Only load is ready"
        assert set(child.report.case_results) == {"load"} and not child.report.delivery_commands
        assert not runtime.log.query(type="report_rejected", worker_id=child.id)
        assert len(runtime.workers) == 2 and not runtime.log.query(type="slice_merged")
        assert root.report.verdict != "PASS"
    finally:
        runtime.log.close()


def test_missing_evidence_is_saved_and_the_worker_only_resubmits_the_gap(tmp_path):
    check = ("run_checks", {"check_scope": _scope("load", "data.txt")})
    runtime, root = _run(tmp_path, {
        "n001-root": [
            [("spawn_batch", {"children": [_dispatch("load")]})], [_collect("n002-work")],
            [check], [("spawn_batch", {"children": [{"template": "reviewer", "task": "Verify."}], "wait": True})],
            [_report("load")],
        ],
        "n002-work": [
            [("report", {"verdict": "PASS", "summary": "Read seven records", "evidence": ["seven"]})],
            [("read_worker_report", {"worker_id": "n002-work"})],
            _write_and_commit("load", {"data.txt": "7", "test_load.py":
                "from pathlib import Path\nassert Path('data.txt').read_text() == '7'\n"}),
            [check], [("report", {"case_results": _report("load")[1]["case_results"]})],
        ],
        "n003-reviewer": [[("run_checks", {})], [_report("load")]],
    })
    try:
        child = runtime.workers["n002-work"]
        results = [e for e in runtime.log.iter_events("tools")
                   if e["worker_id"] == child.id and e["type"] == "tool_result"]
        assert "已收下" in results[0]["result"]
        draft = json.loads(results[1]["result"])
        assert draft["status"] == "pending" and "verdict" not in draft
        assert "case_results" in draft["missing"] and "run_checks" in draft["missing"]
        assert "check_receipt" not in draft
        assert child.report.summary == "Read seven records" and child.report.evidence == ["seven"]
        assert child.report.verdict == root.report.verdict == "PASS"
        assert len(runtime.log.query(type="report", worker_id=child.id)) == 1
        assert not runtime.log.query(type="report_rejected", worker_id=child.id)
    finally:
        runtime.log.close()


def test_self_tests_run_on_uncommitted_bytes_and_reuse_current_plan(tmp_path):
    scope = _scope("load", "data.txt")
    test = ("run_checks", {"check_scope": scope})
    runtime, root = _run(tmp_path, {
        "n001-root": [
            [("spawn_batch", {"children": [_dispatch("load")]})],
            [_collect("n002-work")],
            [test],
            [("spawn_batch", {"children": [{"template": "reviewer", "task": "Verify."}], "wait": True})],
            [_report("load")],
        ],
        "n002-work": [
            [("write", {"path": "data.txt", "content": "7"}),
             ("write", {"path": "test_load.py", "content": "raise AssertionError('failed first')\n"})],
            [test],
            [("write", {"path": "test_load.py", "content":
                        "from pathlib import Path\nassert Path('data.txt').read_text() == '7'\n"})],
            [("run_checks", {"check_scope": {}})],
            [test],
            [("bash", {"command": ["git", "add", "--", "test_load.py", "data.txt"]}),
             ("bash", {"command": ["git", "commit", "-m", "deliver"]})],
            [_report("load")],
        ],
        "n003-reviewer": [[("run_checks", {})], [_report("load")]],
    })
    try:
        checks = runtime.log.query(type="checks_result", worker_id="n002-work")
        assert [row["passed"] for row in checks] == [False, True, True]
        first_git = next(e for e in runtime.log.iter_events("tools")
                         if e["type"] == "tool_call" and e["tool"] == "bash")
        assert checks[-1]["ts"] < first_git["ts"]
        assert not runtime.log.query(type="tool_rejected")
        assert root.report.verdict == "PASS"
        assert (tmp_path / "project/data.txt").read_text() == "7"
    finally:
        runtime.log.close()


def test_only_committed_work_is_merged_and_a_preview_can_stay_in_its_own_tree(tmp_path):
    check = ("run_checks", {"check_scope": _scope("load", "data.txt")})
    runtime, root = _run(tmp_path, {
        "n001-root": [
            [("spawn_batch", {"children": [_dispatch("load")]})], [_collect("n002-work")], [check],
            [("spawn_batch", {"children": [{"template": "reviewer", "task": "Verify."}], "wait": True})],
            [_report("load")],
        ],
        "n002-work": [
            [("write", {"path": "data.txt", "content": "7"}),
             ("write", {"path": "test_load.py", "content":
                        "from pathlib import Path\nassert Path('data.txt').read_text() == '7'\n"}),
             ("write", {"path": "cards.html", "content": "locally generated preview"})],
            [check], [_report("load")],
            [("bash", {"command": ["git", "add", "--", "test_load.py", "data.txt"]}),
             ("bash", {"command": ["git", "commit", "-m", "only the implementation"]})],
            [("report", {})],
        ],
        "n003-reviewer": [[("run_checks", {})], [_report("load")]],
    })
    try:
        worker = runtime.workers["n002-work"]
        pending, = runtime.log.query(type="report_pending", worker_id=worker.id)
        assert "提交" in pending["missing"]
        assert not runtime.log.query(type="report_rejected", worker_id=worker.id)
        assert root.report.verdict == "PASS"
        assert len(runtime.log.query(type="checks_result", worker_id=worker.id)) == 1
        assert not (runtime.workspace.root / "cards.html").exists()
        assert (runtime.workspace.root / worker.dispatch_preflight["slice_checkout"] / "cards.html").is_file()
    finally:
        runtime.log.close()


def test_local_html_captured_before_checks_remains_usable_only_while_unchanged(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("FORCHAT_VISION", "1")
    check = ("run_checks", {"check_scope": _scope("load", "data.txt")})
    runtime, root = _run(tmp_path, {
        "n001-root": [[("spawn_batch", {"children": [_dispatch("load", visual=True)]})],
                      [_collect("n002-work")], [STOP]],
        "n002-work": [
            _write_and_commit("load", {"data.txt": "7", "test_load.py":
                "from pathlib import Path\nassert Path('data.txt').read_text() == '7'\n"}),
            [("write", {"path": "cards.html", "content": "<!doctype html><h1>seven records</h1>"})],
            [("page_interact", {"path": "cards.html", "checkpoints": {"load": 0}, "settle_ms": 0})],
            [check], [_report("load")],
        ],
    })
    try:
        assert runtime.workers["n002-work"].report.verdict == "PASS"
        assert len(runtime.log.query(type="slice_merged")) == 1
        assert not (runtime.workspace.root / "cards.html").exists()
        assert root.report.verdict == "FAIL"
    finally:
        runtime.log.close()


def test_legacy_local_package_can_be_checked_but_only_rebuilt_outputs_reach_review(tmp_path):
    package = ["python", "package.py"]
    offer = {"command": package, "outputs": ["out.txt"]}
    files = {"package.py": "from pathlib import Path\nPath('out.txt').write_text('built')\n",
             "test_export.py": "from pathlib import Path\nassert Path('out.txt').read_text() == 'built'\n"}
    command = ("bash", {"command": package})
    check = ("run_checks", {"check_scope": _scope("export", "package.py", "out.txt")})
    done = _report("export")
    runtime, root = _run(tmp_path, {
        "n001-root": [[("spawn_batch", {"children": [_dispatch("export")]})],
                      [_collect("n002-work")], [command], [check],
                      [("spawn_batch", {"children": [{"template": "reviewer", "task": "Verify."}], "wait": True})],
                      [done]],
        "n002-work": [[("report", {"summary": "Export", "delivery_commands": [offer]})],
                      _write_and_commit("export", files), [command], [check],
                      [("report", {"verdict": "PASS", "case_results": done[1]["case_results"]})]],
        "n003-reviewer": [[("run_checks", {})], [done]],
    }, workflow=_legacy_delivery())
    try:
        assert root.report.verdict == "PASS"
        assert runtime.workers["n002-work"].report.delivery_commands == [offer]
        assert (runtime.workspace.root / "out.txt").read_text() == "built"
        assert "out.txt" in root.report.check_receipt["candidate_files"]
        assert len([e for e in runtime.log.query(type="tool_result", worker_id=root.id)
                    if e.get("delivery_command")]) == 1
    finally:
        runtime.log.close()


def test_report_keeps_the_claim_and_lists_both_missing_receipt_and_bad_command(tmp_path):
    runtime, root = _run(tmp_path, {
        "n001-root": [[("spawn_batch", {"children": [_dispatch("load")], "wait": True})], [STOP]],
        "n002-work": [
            [("report", {"summary": "Verification deferred", "verdict": "PASS",
                         "delivery_commands": [["python", "-c", "print('no')"]]})],
            [("report", {"verdict": "FAIL", "unresolved": ["Need a committed build entry"]})],
        ],
    })
    try:
        held, = runtime.log.query(type="report_pending", worker_id="n002-work")
        assert all(key in held["missing"] for key in ("delivery_commands", "run_checks", "case_results"))
        child = runtime.workers["n002-work"]
        assert child.report.summary == "Verification deferred"
        assert child.report.verdict == "FAIL" and not child.report.delivery_commands
        assert root.report.verdict == "FAIL"
        assert not runtime.log.query(type="report_rejected")
    finally:
        runtime.log.close()


def test_merged_test_revision_is_checked_at_current_head_and_must_be_reviewed(tmp_path):
    test = ("run_checks", {"check_scope": _scope("load", "data.txt")})
    done = _report("load")
    reviewer = ("spawn_batch", {"children": [{"template": "reviewer", "task": "Verify."}], "wait": True})
    runtime, root = _run(tmp_path, {
        "n001-root": [
            [("spawn_batch", {"children": [_dispatch("load")]})],
            [_collect("n002-work")], [test],
            [("send_worker", {"worker_id": "n002-work", "after_delivery": 1,
                              "message": "Tighten the load assertion to exactly seven."})],
            [_collect("n002-work")], [("run_checks", {})], [done], [reviewer], [done],
        ],
        "n002-work": [
            _write_and_commit("load", {"data.txt": "7", "test_load.py":
                "from pathlib import Path\nassert int(Path('data.txt').read_text()) > 0\n"}),
            [test], [done],
            [("write", {"path": "test_load.py", "content":
                        "from pathlib import Path\nassert int(Path('data.txt').read_text()) == 7\n"})],
            [("run_checks", {})],
            [("bash", {"command": ["git", "add", "--", "test_load.py"]}),
             ("bash", {"command": ["git", "commit", "-m", "tighten"]})],
            [done],
        ],
        "n003-reviewer": [[("run_checks", {})], [done]],
    })
    try:
        assert root.report.verdict == "PASS"
        first, latest = runtime.log.query(type="checks_result", worker_id=root.id)
        reviewed, = runtime.log.query(type="checks_result", worker_id="n003-reviewer")
        assert first["receipt"]["baseline"] != latest["receipt"]["baseline"]
        assert latest["receipt"]["baseline"] == reviewed["receipt"]["baseline"]
        assert latest["ts"] < reviewed["ts"]
        assert any(e["reason"] == "required_review" for e in runtime.log.query(type="report_rejected"))
        assert len(runtime.log.query(type="slice_merged")) == 2
    finally:
        runtime.log.close()


def test_dispatch_by_task_and_goals_alone_and_legacy_checks_do_not_block(tmp_path):
    first = {"task": "Read the records", "acceptance_cases": [_case("load")]}
    second = {"task": "Export them", "acceptance_cases": [_case("export")],
              "required_checks": [{"script": "not_created.py"}],
              "check_scope": {"checks": [{"script": "wrong.py"}], "candidate_files": ["not_created.txt"]},
              "required_outputs": ["not_created.txt"], "report_required_outputs": True}
    runtime, root = _run(tmp_path, {
        "n001-root": [[("spawn_batch", {"children": [first, second], "wait": True})],
                      [("spawn_batch", {"children": [first]})], [STOP]],
        "n002-work": [[STOP]], "n003-work": [[STOP]],
    })
    try:
        assert len(runtime.workers) == 3
        assert root.dispatch_preflight["acceptance_cases"] == [_case("load"), _case("export")]
        children = [worker for worker in runtime.workers.values() if worker.parent_id]
        assert {c.task for c in children} == {first["task"], second["task"]}
        assert len({c.dispatch_preflight["work_id"] for c in children}) == 2
        assert all(not c.check_scope and not c.dispatch_preflight.get("checks") for c in children)
        assert len(runtime.log.query(type="spawn_deduplicated")) == 1
        schema = _specs(runtime, root)["dispatch"]["properties"]["children"]["items"]
        assert schema["required"] == ["task"]
        assert {"acceptance_cases", "template", "recheck_of"} <= schema["properties"].keys()
        assert not runtime.log.query(type="spawn_rejected")
    finally:
        runtime.log.close()


def test_nested_plain_language_goals_need_no_keys_or_parent_goal_duplication(tmp_path):
    top = {"task": "Read and summarize", "acceptance_cases": ["Show a total of seven"]}
    leaf = {"task": "Read rows", "acceptance_cases": ["Return two values"]}
    runtime, root = _run(tmp_path, {
        "n001-root": [[("spawn_batch", {"children": [top], "wait": True})], [STOP]],
        "n002-work": [[("spawn_batch", {"children": [leaf], "wait": True})], [STOP]],
        "n003-work": [[STOP]],
    })
    try:
        goals = [w.dispatch_preflight["acceptance_cases"][0]["expected"] for w in runtime.workers.values()]
        assert goals == ["Show a total of seven", "Show a total of seven", "Return two values"]
        assert runtime.workers["n003-work"].parent_id == "n002-work"
        assert root.report.verdict == "FAIL"
    finally:
        runtime.log.close()


def test_partial_followup_blocks_review_even_though_the_form_is_stable(tmp_path):
    check = ("run_checks", {"check_scope": _scope("load", "data.txt")})
    runtime, root = _run(tmp_path, {
        "n001-root": [
            [("spawn_batch", {"children": [_dispatch("load")]})], [_collect("n002-work")], [check],
            [("send_worker", {"worker_id": "n002-work", "after_delivery": 1,
                              "message": "Confirm that the changed input also works."})],
            [("wait_workers", {"worker_ids": ["n002-work"]})],
            [("dispatch", {"children": [{"template": "reviewer", "task": "Review too soon"}]})], [STOP],
        ],
        "n002-work": [
            _write_and_commit("load", {"data.txt": "7", "test_load.py":
                "from pathlib import Path\nassert Path('data.txt').read_text() == '7'\n"}),
            [check], [_report("load")], [STOP],
        ],
    })
    try:
        assert root.checks_passed and runtime.workers["n002-work"].report.verdict == "FAIL"
        fields = _specs(runtime, root)["dispatch"]["properties"]["children"]["items"]["properties"]
        assert "reviewer" in fields["template"]["enum"]
        assert not any(child.template == "reviewer" for child in runtime.workers.values())
        assert runtime.log.query(type="spawn_rejected")
    finally:
        runtime.log.close()


def test_slice_debug_files_and_test_manifest_do_not_turn_into_product_files(tmp_path):
    check = ("run_checks", {"check_scope": _scope("load", "data.txt")})
    report = _report("load")
    probe = ".evidence/check.py"
    run_local = ("run_checks", {"checks": [{"name": "load", "script": probe}],
                                "baseline_files": ["package.json", "tsconfig.local.json"],
                                "candidate_files": ["data.txt"]})
    runtime, root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children": [_dispatch("load")], "wait": True})],
            [check], [("dispatch", {"children": [{"template": "reviewer", "task": "Review."}], "wait": True})],
            [report]],
        "n002-work": [
            _write_and_commit("src", {"data.txt": "7", "test_load.py": "assert True"}),
            [("write", {"path": "package.json", "content": "{}"}),
             ("write", {"path": "tsconfig.local.json", "content": "{}"}),
             ("write", {"path": probe, "content": "from pathlib import Path\nassert Path('data.txt').read_text()=='7'"})],
            [run_local], [report]],
        "n003-reviewer": [[("run_checks", {})], [report]],
    })
    try:
        assert root.report.verdict == "PASS"
        assert runtime.workers["n002-work"].report.verdict == "PASS"
        assert not runtime.log.query(type="report_pending")
        assert not any((tmp_path / "project" / f).exists() for f in ("package.json", probe, "tsconfig.local.json"))
        assert (tmp_path / "project/data.txt").read_text() == "7"
    finally:
        runtime.log.close()
