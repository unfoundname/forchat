"""Final acceptance uses the workspace that actually passed unscoped checks."""
from __future__ import annotations

import json
import shutil

import pytest

from forchat import exec as exec_mod
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef, unscoped_checks
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build
from forchat.worktree import GitWorktreeFactory, git_at, initialize_snapshot_repository


@pytest.mark.parametrize(("script", "reason", "diagnostic"), [
    ("broken.py", "check_failed", "FAIL(exit=3)"),
    ("missing.py", "check_unavailable", "脚本不存在"),
])
def test_failed_checks_explain_which_stage_failed(tmp_path, script, reason, diagnostic):
    ws = RunWorkspace.at(tmp_path / "workspace")
    (ws.root / "broken.py").write_text("print('PASS layout\\n' * 800 + 'FAIL unexpected destination' + "
                                       "'\\nPASS layout' * 800)\nraise SystemExit(3)", encoding="utf-8")
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "accept", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {"root": {"role": "verify", "tools": ["run_checks", "report"], "require_checks": True}},
    }, tmp_path, known_tools=set(tools))
    runtime = Runtime(workflow, FakeProvider([
        tool_chunks([("run_checks", {"checks": [{"name": "layout", "script": script}]})]),
        tool_chunks([("report", {"verdict": "FAIL", "summary": "blocked"})]),
    ]), tmp_path / "run", workspace=ws, external_tools=tools, guard=Policy(ws.root).check)
    try:
        worker = runtime.start("Check the candidate")
        checked, = runtime.log.query(type="checks_result", worker_id=worker.id)
        assert checked["reason"] == reason and checked["passed"] is False
        assert "layout" in checked["detail"] and diagnostic in checked["detail"]
        if script == "broken.py":
            assert "FAIL unexpected destination" in checked["detail"]
    finally:
        runtime.log.close()


@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize("mutates", [False, True])
def test_shell_after_check_validates_actual_candidate(tmp_path, scoped, mutates):
    ws = RunWorkspace.at(tmp_path / "workspace")
    candidate = ws.root / "app.txt"
    candidate.write_text("before", encoding="utf-8")
    (ws.root / "check.py").write_text("print('ok')", encoding="utf-8")
    scope = {"checks": [{"script": "check.py"}], "candidate_files": ["app.txt"]}
    tools = build()

    def shell(_):
        if mutates:
            candidate.write_text("after", encoding="utf-8")
        return candidate.read_text(encoding="utf-8")

    tools["bash"] = (tools["bash"][0], shell)
    definition = WorkflowDef.from_dict({
        "name": "receipt", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {"root": {"role": "verify", "tools": ["run_checks", "bash", "report"],
                             "require_checks": True, **({"check_scope": scope} if scoped else {})}},
    }, tmp_path, known_tools=set(tools))
    sequence = [("run_checks", {} if scoped else {"checks": scope["checks"]}),
                ("bash", {"command": ["inspect"]}), ("report", {"summary": "verified", "verdict": "PASS"})]
    if mutates:
        sequence.append(("report", {"summary": "candidate changed", "verdict": "FAIL"}))
    runtime = Runtime(definition, FakeProvider([tool_chunks([call]) for call in sequence]),
                      tmp_path / "run", workspace=ws, external_tools=tools, guard=Policy(ws.root).check)
    try:
        root = runtime.start("verify candidate")
        assert root.report.verdict == ("FAIL" if mutates else "PASS")
        assert len(runtime.log.query(type="report_rejected")) == int(mutates)
    finally:
        runtime.log.close()


@pytest.mark.parametrize("process", [False, True])
@pytest.mark.parametrize("mutates", [False, True])
def test_sibling_check_effects_invalidate_unscoped_acceptance(tmp_path, monkeypatch, process, mutates):
    ws = RunWorkspace.at(tmp_path / "workspace")
    run_dir = ws.root / ".private-run"
    relative = "node_modules/fixture/candidate.txt"
    candidate = ws.root / relative
    candidate.parent.mkdir(parents=True)
    candidate.write_text("original", encoding="utf-8")
    (ws.root / "root_check.py").write_text(
        f"from pathlib import Path\nassert Path({relative!r}).read_text() in ('original', 'changed')\n",
        encoding="utf-8",
    )
    sibling = (f"Path({relative!r}).write_text('changed', encoding='utf-8')" if mutates
               else f"assert Path({relative!r}).read_text() == 'original'")
    (ws.root / "sibling_check.py").write_text("from pathlib import Path\n" + sibling + "\n", encoding="utf-8")
    tools = build()
    scoped_check = {"checks": [{"script": "sibling_check.py"}], "candidate_files": [relative]}
    definition = WorkflowDef.from_dict({
        "name": "workspace-check-effects", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "coordinate", "tools": ["spawn", "run_checks", "report"], "can_spawn": ["sibling"],
                     "required_review": "sibling", "require_checks": True},
            "sibling": {"role": "review the candidate", "tools": ["run_checks", "report"], "require_checks": True,
                        **({"check_scope": scoped_check} if not mutates else {})},
        },
    }, tmp_path, known_tools=set(tools))
    report = tool_chunks([("report", {"verdict": "PASS", "summary": "Verified current workspace"})])
    root_check = tool_chunks([("run_checks", {"checks": [{"script": "root_check.py"}]})])
    reviewer_check = tool_chunks([("run_checks", {"checks": scoped_check["checks"]} if mutates else {})])
    root_turns = [root_check, tool_chunks([("spawn", {"template": "sibling", "task": "Review", "wait": True})]), report]
    if mutates:
        root_turns.extend([root_check, report])
    if process:
        script = tmp_path / "script.json"
        script.write_text(json.dumps([reviewer_check, report]), encoding="utf-8")
        monkeypatch.setenv("FORCHAT_CHILD_SCRIPT", str(script))
    runtime = Runtime(definition, FakeProvider(TemplateResponder({
        "root": root_turns, "sibling": [reviewer_check, report],
    })), run_dir, workspace=ws, external_tools=tools, guard=Policy(ws.root).check,
                      process_workers=process, spawn_process=exec_mod.spawn)
    try:
        root = runtime.start("Check the final workspace before delivery")
        assert root.status == "done" and runtime.workers["n002-sibling"].status == "done"
        rejections = runtime.log.query(type="report_rejected", worker_id=root.id)
        invalidated = runtime.log.query(type="checks_invalidated", worker_id=root.id)
        assert candidate.read_text(encoding="utf-8") == ("changed" if mutates else "original")
        assert len(runtime.log.query(type="checks_result", worker_id=root.id)) == 1 + int(mutates)
        if mutates:
            rejected, = rejections
            assert rejected["reason"] == "checks" and "工作区内容已变化" in rejected["error"]
            assert len(invalidated) == 1 and invalidated[0]["delivery"] == root.delivery
        else:
            assert not rejections and not invalidated
    finally:
        runtime.log.close()


@pytest.mark.skipif(shutil.which("git") is None, reason="Git is required for linked worktrees")
@pytest.mark.parametrize(("change", "accepted"), [
    ("add-checkout", True), ("edit-checkout", True), ("new-ref", True),
    ("edit-candidate", False), ("unregistered-directory", False), ("ordinary-file", False),
])
def test_unscoped_receipt_tracks_the_git_integration_candidate(tmp_path, change, accepted):
    workspace = RunWorkspace.at(tmp_path / "project")
    repo = workspace.root
    candidate = repo / "candidate.txt"
    candidate.write_text("first", encoding="utf-8")
    (repo / "check.py").write_text(
        "from pathlib import Path\nassert Path('candidate.txt').is_file()\n", encoding="utf-8",
    )
    initialize_snapshot_repository(repo)
    tree_root = repo / ".worktrees"
    factory = GitWorktreeFactory(repo, tree_root)
    if change == "edit-checkout":
        candidate = factory("slice").path / "candidate.txt"
    elif change == "unregistered-directory":
        factory("slice")  # A real checkout next to an unrelated directory of user files.
        candidate = tree_root / "drafts" / "note.txt"
        candidate.parent.mkdir()
        candidate.write_text("first", encoding="utf-8")
    elif change == "ordinary-file":
        candidate = tree_root
        candidate.write_text("first", encoding="utf-8")

    check = tool_chunks([("run_checks", {"checks": [{"script": "check.py"}]})])
    report = tool_chunks([("report", {"verdict": "PASS", "summary": "Checked."})])
    turns = iter([check, report, tool_chunks([("report", {"verdict": "FAIL", "summary": "Recheck."})])])

    def respond(_messages):
        result = next(turns)
        if result is report:
            # An independent change lands after the check, before the reporter's next turn.
            if change == "add-checkout":
                factory("slice")
            elif change == "new-ref":
                changed = git_at(repo, "branch", "parallel-review", "HEAD", timeout=10)
                assert changed.returncode == 0, changed.stderr
            else:
                candidate.write_text("second", encoding="utf-8")
        return result

    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "integration-review", "entry": "review", "limits": {"shared_workspace": True},
        "workers": {"review": {"role": "Verify.", "tools": ["run_checks", "report"], "require_checks": True}},
    }, tmp_path, known_tools=set(tools))
    runtime = Runtime(workflow, FakeProvider(respond), tmp_path / "run", workspace=workspace,
                      worktree_factory=factory, external_tools=tools, guard=Policy(repo).check)
    try:
        reviewer = runtime.start("Check the current integration candidate.")
        assert reviewer.report.verdict == ("PASS" if accepted else "FAIL")
        rejected = runtime.log.query(type="report_rejected", worker_id=reviewer.id)
        if accepted:
            assert not rejected
        else:
            assert len(rejected) == 1 and rejected[0]["reason"] == "checks"
            assert "工作区内容已变化" in rejected[0]["error"]
    finally:
        runtime.log.close()


@pytest.mark.parametrize("limit", ["entries", "bytes", "coincident"])
def test_unscoped_checks_need_explicit_scope_if_workspace_cannot_be_verified(tmp_path, monkeypatch, limit):
    ws = RunWorkspace.at(tmp_path / "workspace")
    (ws.root / "verify.py").write_text("print('checked')\n", encoding="utf-8")
    run_dir = ws.root if limit == "coincident" else tmp_path / "run"
    if limit == "entries":
        monkeypatch.setattr(unscoped_checks, "_MAX_ENTRIES", 0)
    elif limit == "bytes":
        monkeypatch.setattr(unscoped_checks, "_MAX_BYTES", 1)
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "bounded-legacy-check", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {"root": {"role": "verify", "tools": ["run_checks", "report"], "require_checks": True}},
    }, tmp_path, known_tools=set(tools))
    runtime = Runtime(workflow, FakeProvider([
        tool_chunks([("run_checks", {"checks": [{"script": "verify.py"}]})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "Checked"})]),
        tool_chunks([("report", {"verdict": "FAIL", "summary": "File range must be declared"})]),
    ]), run_dir, workspace=ws, external_tools=tools, guard=Policy(ws.root).check)
    try:
        root = runtime.start("Verify a bounded workspace")
        assert root.report.verdict == "FAIL"
        checked, = runtime.log.query(type="checks_result", worker_id=root.id)
        assert checked["passed"] is False and checked["reason"] == "receipt_unavailable"
        assert "check_scope" in checked["detail"]
        rejected, = runtime.log.query(type="report_rejected", worker_id=root.id)
        assert rejected["reason"] == "checks" and "check_scope" in rejected["error"]
    finally:
        runtime.log.close()
