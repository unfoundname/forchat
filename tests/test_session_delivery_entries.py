"""Project session dispatch should not make an optional package setup a mandatory deliverable."""
from __future__ import annotations

import shutil

import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import _dispatch, _report, _write_and_commit

from forchat.node_check_entries import NPM_INSTALL
from forchat.workflows.delivery.delivery_commands import delivery_plan
from forchat.workflows.delivery.entry_command_plan import existing_project_command
from forchat.worktree import initialize_snapshot_repository

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")
_SEED = {"package.json": '{"name":"offline","version":"1.0.0"}', "package-lock.json": "{}"}


def _scenario(check, files, commands, *, finish=True):
    report = _report("version")
    approve = [[("run_checks", {"check_scope": check})],
               [("dispatch", {"children": [{"template": "reviewer", "task": "Check independently."}], "wait": True})],
               [report]]
    stop = [[("report", {"verdict":"FAIL", "summary":"Waiting for required entry."})]]
    return {
        "n001-root": [
            [("dispatch", {"children":[_dispatch("version")], "wait":True})],
            *(approve if finish else stop),
        ],
        "n002-work": [
            _write_and_commit("offline", files),
            [("run_checks", {"check_scope": check})],
            [("report", {**report[1], "delivery_commands":commands})],
        ],
        **({"n003-reviewer": [[("run_checks", {})], [report]]} if finish else {}),
    }


def test_lockfile_does_not_force_install_for_offline_docs_and_empty_list_is_no_offer(tmp_path):
    check = {"checks": [{"name":"version","script":"check.py"}], "candidate_files":["guide.md"]}
    files = {"guide.md":"A short guide.","check.py":"from pathlib import Path\nassert Path('guide.md').is_file()"}
    rt, root = _run(tmp_path, _scenario(check, files, []), seed=_SEED)
    try:
        plan = delivery_plan(rt, root)
        assert any(c.argv == NPM_INSTALL for c in plan.commands)
        assert not plan.pending and not (rt.workspace.root/"node_modules").exists()
        assert not rt.log.query(type="report_pending")
        assert root.report.verdict == rt.workers["n003-reviewer"].report.verdict == "PASS"
        for item in (root, rt.workers["n003-reviewer"]):
            assert rt.log.query(type="checks_result", worker_id=item.id)[0]["passed"]
    finally:
        rt.log.close()


def test_explicit_dependency_install_is_still_required(tmp_path):
    check = {"checks": [{"name":"version","script":"check.py"}], "candidate_files":["guide.md"]}
    files = {"guide.md":"Offline.", "check.py":"assert True"}
    rt, root = _run(tmp_path, _scenario(check, files, [list(NPM_INSTALL)], finish=False), seed=_SEED)
    try:
        plan = delivery_plan(rt, root)
        assert "npm" in plan.pending and not plan.checkable
        assert root.report.verdict != "PASS"
    finally:
        rt.log.close()


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_node_test_is_verified_by_matching_check_without_a_second_command(tmp_path):
    argv = ["node","--test","version.test.mjs"]
    check = {"checks": [{"name":"version","script":"node","args":argv[1:]}],
             "candidate_files":["version.test.mjs", "package.json"]}
    files = {"version.test.mjs": "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
             "test('works',()=>assert.equal(2+2,4));\n"}
    rt, root = _run(tmp_path, _scenario(check, files, [argv]), seed=_SEED)
    try:
        assert root.report.verdict == "PASS"
        assert not delivery_plan(rt, root).pending
        for item in (root, rt.workers["n003-reviewer"]):
            proof, = rt.log.query(type="checks_result", worker_id=item.id)
            assert proof["passed"]
            assert not any(e.get("delivery_command") for e in rt.log.query(type="tool_result", worker_id=item.id))
    finally:
        rt.log.close()


def test_node_test_requires_real_tracked_files_and_safe_runner_arguments(tmp_path):
    tree = tmp_path / "subject"
    tree.mkdir()
    (tree/"ok.mjs").write_text("console.log(1)")
    initialize_snapshot_repository(tree)
    (tree/"loose.mjs").write_text("console.log(2)")
    def allowed(*args):
        return existing_project_command(tree, ["node", "--test", *args], allow_script_args=True)
    assert allowed("ok.mjs")
    assert not allowed("loose.mjs")
    assert not allowed("ok.mjs", "../loose.mjs")
    assert not allowed("ok.mjs", "missing.mjs")
    assert not allowed("--eval", "ok.mjs")
    assert not allowed()
