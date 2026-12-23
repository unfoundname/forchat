"""Exercise real concurrent scripts and their independent, version-bound receipts."""
from __future__ import annotations

import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import _report, _write_and_commit

from forchat import subproc
from forchat.check_specs import check_scope_problem
from forchat.checks import run_python_checks


def _pair():
    return [{"name": name, "script": "pair.py", "parallel": True, "args": [name, other]}
            for name, other in [("left", "right"), ("right", "left")]]


@pytest.mark.skipif(not shutil.which("git"), reason="Git worktrees required")
def test_bad_parallel_entry_does_not_hide_valid_sibling_or_produce_a_pass(tmp_path):
    batch = {"candidate_files": ["app.txt"], "checks": [
        {"name": "broken", "script": "node", "args": ["-e", "throw Error()"], "parallel": True},
        {"name": "valid", "script": "test.py", "parallel": True}]}
    partial = ("report", {"verdict": "FAIL", "summary": "Verifier not ready"})
    rt, root = _run(tmp_path, {
        "n001-root": [[("dispatch", {"children": [{"task": "Check", "acceptance_cases": ["valid"]}],
                                     "wait": True})], [partial]],
        "n002-work": [_write_and_commit("check", {"test.py": "print('ran-valid')", "app.txt": "ok"}),
                      [("run_checks", batch)], [_report("valid")], [partial]],
    })
    try:
        child = rt.workers["n002-work"]
        replies = [e["result"] for e in rt.log.iter_events("tools")
                   if e["type"] == "tool_result" and e.get("tool") == "run_checks"]
        assert len(replies) == 1
        assert replies[0].startswith("验收总结果：FAIL") and "ran-valid" in replies[0]
        assert "broken" in replies[0] and "@@CHECK_EVIDENCE" not in replies[0]
        event, = rt.log.query(type="checks_result", worker_id=child.id)
        assert not event["passed"] and not event.get("receipt")
        assert [r["status"] for r in event["items"]] == ["not_run", "pass"]
        assert not child.check_receipt and child.report.verdict == "FAIL"
        assert root.report.verdict == "FAIL" and not rt.log.query(type="slice_merged")
    finally:
        rt.log.close()


def test_parallel_group_is_joined_before_the_next_serial_check_and_keeps_failure(tmp_path):
    (tmp_path / "pair.py").write_text(
        "import time, sys\nfrom pathlib import Path\n"
        "_, me, other = sys.argv\nassert Path('setup').exists()\n"
        "Path(me).write_text('running')\n"
        "until=time.monotonic()+3\n"
        "while not Path(other).exists() and time.monotonic()<until: time.sleep(0.02)\n"
        "assert Path(other).exists(), 'independent checks did not overlap'\n"
        "Path(me+'.done').touch()\nraise SystemExit(3 if me=='left' else 0)\n")
    (tmp_path / "setup.py").write_text("from pathlib import Path\nPath('setup').touch()\n")
    (tmp_path / "after.py").write_text(
        "from pathlib import Path\nassert all(Path(n+'.done').exists() for n in ('left','right'))\n")
    batch = [{"script": "setup.py"}, *_pair(), {"script": "after.py"}]
    results = run_python_checks(batch, tmp_path, 10)
    assert results["status"] == "fail"
    assert [s["returncode"] for s in results["checks"]] == [0, 3, 0, 0], results
    assert not check_scope_problem({"checks": batch, "candidate_files": ["setup.py"]})
    assert check_scope_problem({"checks": [{"script": "setup.py", "parallel": "false"}],
                                "candidate_files": ["setup.py"]})


def test_parallel_checks_obey_worker_cancellation_and_do_not_start_queued_commands(tmp_path):
    identity = "parallel-" + uuid4().hex
    (tmp_path / "slow.py").write_text(
        "import time, sys\nfrom pathlib import Path\nPath(sys.argv[1]).touch()\ntime.sleep(12)\n")

    def check():
        with subproc.worker_context(identity):
            return run_python_checks([{"script": "slow.py", "args": [f"start-{i}"], "parallel": True}
                                      for i in range(6)], tmp_path, 20)

    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(check)
        try:
            until = time.monotonic() + 7
            while len(list(tmp_path.glob("start-*"))) < 4 and time.monotonic() < until:
                time.sleep(0.05)
        finally:
            subproc.cancel_worker(identity)
        with pytest.raises(subproc.Cancelled):
            task.result(timeout=5)
    assert len(list(tmp_path.glob("start-*"))) == 4


@pytest.mark.skipif(not shutil.which("git"), reason="Git worktrees required")
@pytest.mark.parametrize("overlap", [False, True])
def test_every_worker_runs_the_same_parallel_checks_in_separate_evidence_directories(tmp_path, overlap):
    script = (
        "import os, sys, time\nfrom pathlib import Path\n"
        "_, me, other = sys.argv\n"
        "scratch=Path(os.environ['FORCHAT_EVIDENCE_DIR'])\n"
        "with (scratch/'report.txt').open('x') as f: f.write(me)\n"
        "(scratch.parent/me).touch()\n"
        "until=time.monotonic()+5\n"
        "while not (scratch.parent/other).exists() and time.monotonic()<until: time.sleep(0.02)\n"
        "assert (scratch.parent/other).exists()\n"
        "assert Path('app.txt').read_text() == 'ok'\n")
    scope = {"checks": _pair(), "candidate_files": ["app.txt"]}
    if overlap:
        scope["checks"][0]["covers"] = ["left", "right"]
        scope["checks"][1]["covers"] = ["right"]
    run = ("run_checks", {"check_scope": scope})
    report = _report("left")
    report[1]["case_results"].update(_report("right")[1]["case_results"])
    rt, root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children": [{"task": "Verify", "acceptance_cases": ["left", "right"]}], "wait": True})],
            [run],
            [("dispatch", {"children": [{"template": "reviewer", "task": "Check the pair"}], "wait": True})],
            [report]],
        "n002-work": [_write_and_commit("pair", {"pair.py": script, "app.txt": "ok"}), [run], [report]],
        "n003-reviewer": [[("run_checks", {})], [report]],
    })
    try:
        assert root.report.verdict == "PASS"
        for w in rt.workers.values():
            check, = rt.log.query(type="checks_result", worker_id=w.id)
            assert check["passed"]
            assert [(item["name"], item["exit_code"]) for item in check["items"]] == [("left", 0), ("right", 0)]
            assert all(item["elapsed_ms"] >= 0 for item in check["items"])
            folder = rt.workspace.root / (w.dispatch_preflight or {}).get("slice_checkout", ".")
            actual = list((folder / ".screenshots" / w.id).rglob("report.txt"))
            assert sorted(file.read_text() for file in actual) == ["left", "right"]
            assert all(item["parallel"] for item in w.check_receipt.checks)
            if overlap:
                assert [c["covers"] for c in w.check_receipt.checks] == [["left", "right"], ["right"]]
        assert root.check_receipt == rt.workers["n003-reviewer"].check_receipt
    finally:
        rt.log.close()
