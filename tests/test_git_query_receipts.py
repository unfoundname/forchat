"""A Git inspection between review and publication must preserve a valid candidate."""
import hashlib
import os
from threading import RLock
from types import SimpleNamespace

import pytest
from test_project_worktree_delivery import git, init_repo
from test_required_review import report, spawn

from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.git_args import git_query, powershell_inspection
from forchat.primitives.store import EventLog
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build


def exercise_review(tmp_path, commands, *, modify_after_query=False, shell_command=None, rejected=False,
                    with_history=False):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    candidate = workspace.root / "candidate.txt"
    candidate.write_bytes(b"initial\n")
    init_repo(workspace.root, candidate.name)
    if with_history:
        git(workspace.root, "-c", "user.name=QA", "-c", "user.email=qa@example.invalid",
            "commit", "--allow-empty", "-m", "Advance the checkout")
    git(workspace.root, "branch", "forchat/review-source")
    candidate.write_bytes(b"ready\n")
    (workspace.root / "verify.py").write_text(
        "from pathlib import Path\nassert Path('candidate.txt').read_bytes() == b'ready\\n'\n",
        encoding="utf-8",
    )
    tools = build()
    definition = WorkflowDef.from_dict({
        "name": "git-query-review", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "Deliver the checked file", "tools": ["git", "bash", "run_checks", "spawn", "report"],
                     "can_spawn": ["reviewer"], "required_review": "reviewer", "require_checks": True,
                     "check_scope": {"checks": [{"script": "verify.py"}], "candidate_files": [candidate.name]}},
            "reviewer": {"role": "Review this candidate", "tools": ["report"]},
        },
    }, base_dir=tmp_path, known_tools=set(tools))
    submit = tool_chunks([("report", {"verdict": "PASS", "summary": "Checked", "include_check_receipt": True})])
    shell_reply = [tool_chunks([("bash", {"command": shell_command})])] if shell_command else []
    replies = TemplateResponder({
        "root": [tool_chunks([("run_checks", {})]), spawn("reviewer"),
                 *[tool_chunks([("git", {"args": args})]) for args in commands], *shell_reply, submit, report("FAIL")],
        "reviewer": [report()],
    })

    def respond(messages):
        answer = replies(messages)
        if modify_after_query and answer is submit:
            candidate.write_bytes(b"changed outside the runtime\n")
        return answer

    runtime = Runtime(definition, FakeProvider(respond), tmp_path / "run", workspace=workspace,
                      external_tools=tools, guard=Policy(workspace.root).check)
    try:
        root = runtime.start("Inspect the reviewed Git candidate and submit it.")
        events = runtime.log.read()
        results = [e["result"] for e in events if e["type"] == "tool_result" and e["tool"] == "git"]
        assert len(results) == len(commands)
        assert all(str(r).startswith(("错误", "[exit code")) == rejected for r in results), results
        return root.report, events
    finally:
        runtime.log.close()


def test_git_queries_preserve_frozen_review_and_receipt(tmp_path):
    result, events = exercise_review(tmp_path, [
        ["rev-parse", "--show-toplevel"], ["rev-parse", "--short", "HEAD"],
        "status --porcelain", ["log", "--oneline", "-3"],
        "branch --show-current", ["diff", "HEAD", "--stat"], ["diff", "HEAD", "--", "candidate.txt"],
        ["show", "--stat", "--oneline", "HEAD"], ["show", "--stat", "HEAD..HEAD"], ["diff", "--stat", "HEAD..HEAD"],
        ["show", "--stat", "--patch", "HEAD"],
        '["show", "--stat", "--format=%H%n%s", "HEAD"]',
        '["show", "--stat", "--name-status", "--format=%H%n%s", "HEAD"]',
        ["branch", "-a", "--format=%(refname:short) %(objectname:short)"],
        ["branch", "-v"],
        ["branch", "-v", "--list", "forchat/*"],
        '["worktree", "list"]', ["worktree", "list", "-v"], ["worktree", "list", "--verbose"],
        ["worktree", "list", "--porcelain"], ["worktree", "list", "--porcelain", "-z"],
        ["log", "--oneline", "-3", "forchat/review-source"],
        ["diff", "HEAD", "forchat/review-source", "--", "candidate.txt"],
        ["status", "--porcelain", "--", "candidate.txt"],
    ])
    assert result.verdict == "PASS"
    assert result.check_receipt["candidate_files"] == {"candidate.txt": hashlib.sha256(b"ready\n").hexdigest()}
    assert not any(e["type"] in {"review_inputs_changed", "checks_invalidated"} for e in events)


def test_git_status_untracked_inspection_preserves_frozen_review_and_receipt(tmp_path):
    result, events = exercise_review(tmp_path, [
        ["status", "--short", "--untracked-files=all"],
        ["status", "--porcelain=v1", "--untracked-files=no", "--", "candidate.txt"],
        ["status", "--porcelain=v2", "--untracked-files=normal"],
    ])
    assert result.verdict == "PASS"
    assert result.check_receipt["candidate_files"] == {"candidate.txt": hashlib.sha256(b"ready\n").hexdigest()}
    assert not any(e["type"] in {"review_inputs_changed", "checks_invalidated"} for e in events)


def test_archived_heavy_git_inspections_preserve_frozen_review_and_receipt(tmp_path):
    result, events = exercise_review(tmp_path, [
        ["diff", "--stat", "HEAD~1", "HEAD"],
        ["log", "--all", "--oneline", "--decorate", "-40"],
        ["diff", "--cached", "--check"],
        ["diff", "--stat", "HEAD~1...HEAD"],
        ["diff", "--shortstat", "HEAD~1", "HEAD"],
        '["status", "--porcelain", "--ignored=no"]',
        '["log", "HEAD", "-3", "--stat", "--oneline"]',
        '["log", "--oneline", "-1", "HEAD^1"]',
    ], with_history=True)
    assert result.verdict == "PASS"
    assert result.check_receipt["candidate_files"] == {"candidate.txt": hashlib.sha256(b"ready\n").hexdigest()}
    assert not any(e["type"] in {"review_inputs_changed", "checks_invalidated"} for e in events)


def test_ancestry_false_returns_a_normal_git_result_without_losing_receipt(tmp_path):
    result, events = exercise_review(tmp_path, [["merge-base", "--is-ancestor", "HEAD", "HEAD~1"]],
                                     with_history=True)
    assert result.verdict == "PASS"
    call = next(e for e in events if e["type"] == "tool_result" and e["tool"] == "git")
    assert "祖先关系：否" in call["result"] and "[exit code 1]" in call["result"]
    assert call.get("passed") is not False


@pytest.mark.parametrize("args", [
    ["show", "HEAD:candidate.txt"],
    ["rev-parse", "HEAD:candidate.txt", "forchat/review-source:candidate.txt"],
    ["log", "--all", "--oneline", "-4", "--", "candidate.txt"],
    ["log", "--branches", "--oneline", "-n", "6", "--", "candidate.txt"],
    ["log", "--graph", "--oneline", "-4"],
    ["log", "-1", "--format=%H %s"],
    ["rev-parse", "forchat/review-source"],
])
def test_git_committed_file_queries_preserve_frozen_review_and_receipt(tmp_path, args):
    result, events = exercise_review(tmp_path, [args])
    assert result.verdict == "PASS"
    assert result.check_receipt["candidate_files"] == {"candidate.txt": hashlib.sha256(b"ready\n").hexdigest()}
    assert not any(e["type"] in {"review_inputs_changed", "checks_invalidated"} for e in events)


def test_git_options_rejected_before_launch_do_not_discard_valid_review(tmp_path):
    result, events = exercise_review(tmp_path, [[
        "-c", "user.name=test worker", "-c", "user.email=worker@example.invalid",
        "commit", "-m", "should not write", "--", "candidate.txt",
    ]], rejected=True)
    assert result.verdict == "PASS"
    assert not any(e["type"] in {"review_inputs_changed", "checks_invalidated"} for e in events)
    assert any("子命令 -c 不在白名单" in e.get("result", "") for e in events if e["type"] == "tool_result")


@pytest.mark.parametrize("args", [["add", "--", "candidate.txt"], "branch candidate-copy",
                                  ["diff", "HEAD", "--output=review.patch"]])
def test_git_writes_reopen_checks_and_review(tmp_path, args):
    result, events = exercise_review(tmp_path, [args])
    root = tmp_path / "workspace"
    if args == "branch candidate-copy":
        assert git(root, "rev-parse", "--verify", "refs/heads/candidate-copy") == git(root, "rev-parse", "HEAD")
    elif args[0] == "add":
        assert git(root, "diff", "--cached", "--name-only") == "candidate.txt"
    else:
        assert "+ready" in (root / "review.patch").read_text(encoding="utf-8")
    assert result.verdict == "FAIL"
    for kind in ("review_inputs_changed", "checks_invalidated"):
        assert any(e["type"] == kind and e["tool"] == "git" for e in events)


def test_readonly_query_cannot_publish_changed_file(tmp_path):
    result, events = exercise_review(tmp_path, ["status --porcelain"], modify_after_query=True)
    assert result.verdict == "FAIL"
    assert any(e["type"] == "report_rejected" and e["reason"] == "checks" for e in events)


def _shell_result(tmp_path):
    # The 500-character event preview can end mid-filename in a nested worktree.
    tools = EventLog.iter_existing(tmp_path / "run", stream="tools")
    result, = (e["result"] for e in tools if e["type"] == "tool_result" and e["tool"] == "bash")
    return result


@pytest.mark.skipif(os.name != "nt", reason="PowerShell only")
@pytest.mark.parametrize("mutating,expected", [(False, "PASS"), (True, "FAIL")])
def test_review_after_real_powershell_git_pipeline(tmp_path, mutating, expected):
    command = ("git rev-parse HEAD; git status --short --untracked-files=all; "
               "git show --unified=0 --stat HEAD | Select-String -Pattern '^\\+\\+\\+|^@@|files changed'")
    if mutating:
        command += "; git add -- candidate.txt"
    result, events = exercise_review(tmp_path, [], shell_command=command)
    assert result.verdict == expected
    assert "\nexit=0\n" in _shell_result(tmp_path)
    assert any(event["type"] == "review_inputs_changed" for event in events) is mutating


@pytest.mark.skipif(os.name != "nt", reason="PowerShell only")
@pytest.mark.parametrize("mutating", [False, True])
def test_scoped_review_after_exact_git_show_out_string_pipeline(tmp_path, mutating):
    command = "git status --porcelain; git rev-parse HEAD; git show --stat --oneline HEAD | Out-String"
    assert powershell_inspection(command).endswith(" | Microsoft.PowerShell.Utility\\Out-String")
    if mutating:
        command += "; git add -- candidate.txt"
        assert powershell_inspection(command) is None
    report, events = exercise_review(tmp_path, [], shell_command=command)
    assert report.verdict == ("FAIL" if mutating else "PASS")
    result = _shell_result(tmp_path)
    assert "\nexit=0\n" in result and "initial version" in result
    assert any(e["type"] == "review_inputs_changed" for e in events) is mutating
    assert any(e["type"] == "report_rejected" for e in events) is mutating


@pytest.mark.skipif(os.name != "nt", reason="PowerShell only")
@pytest.mark.parametrize("mutating", [False, True])
def test_review_after_powershell_show_with_literal_metadata_format(tmp_path, mutating):
    command = ('git branch --show-current; git rev-parse HEAD; '
               'git show --stat --format="%h %s%n%an <%ae>" HEAD; '
               'git status --porcelain; git log --oneline -2')
    if mutating:
        command += "; git add -- candidate.txt"
    assert (powershell_inspection(command) is None) is mutating
    report, events = exercise_review(tmp_path, [], shell_command=command)
    assert report.verdict == ("FAIL" if mutating else "PASS")
    result = _shell_result(tmp_path)
    assert "\nexit=0\n" in result and "initial version" in result and "QA <qa@example.invalid>" in result
    assert any(e["type"] == "review_inputs_changed" for e in events) is mutating


@pytest.mark.skipif(os.name != "nt", reason="PowerShell only")
def test_review_after_real_powershell_candidate_hashes(tmp_path):
    command = (
        "git show --stat --oneline HEAD | Select-Object -First 4; git rev-parse HEAD:candidate.txt;"
        " Get-FileHash -Algorithm SHA256 candidate.txt,verify.py | Format-Table -AutoSize Path,Hash;"
        " (Get-FileHash candidate.txt -Algorithm SHA256).Hash"
    )
    result, events = exercise_review(tmp_path, [], shell_command=command)
    assert result.verdict == "PASS"
    output = _shell_result(tmp_path)
    assert "\nexit=0\n" in output
    assert hashlib.sha256(b"ready\n").hexdigest() in output.lower()
    assert not any(event["type"] == "review_inputs_changed" for event in events)


@pytest.mark.skipif(os.name != "nt", reason="PowerShell only")
def test_powershell_queries_of_named_refs_and_scoped_paths_preserve_review(tmp_path):
    command = ("git log --oneline -3 forchat/review-source; "
               "git log --all --oneline -4 -- candidate.txt; "
               "git rev-parse forchat/review-source; "
               "git diff HEAD forchat/review-source -- candidate.txt; "
               "git status --porcelain -- candidate.txt; "
               "git -c core.pager=cat log --oneline -3")
    result, events = exercise_review(tmp_path, [], shell_command=command)
    assert result.verdict == "PASS"
    output = _shell_result(tmp_path)
    assert "\nexit=0\n" in output and " M candidate.txt" in output
    assert not any(event["type"] in {"review_inputs_changed", "checks_invalidated"} for event in events)


@pytest.mark.skipif(os.name != "nt", reason="PowerShell only")
@pytest.mark.parametrize("ancestor,changed,verdict,exit_code", [
    ("HEAD", False, "PASS", 0), ("HEAD", True, "FAIL", 0), ("missing-baseline", False, "FAIL", 128),
])
def test_ancestry_echo_keeps_real_git_status_and_only_current_receipts(tmp_path, ancestor, changed, verdict, exit_code):
    command = f'git cat-file -t HEAD; git merge-base --is-ancestor {ancestor} HEAD; echo "ancestor-exit=$?"'
    reading = powershell_inspection(command)
    assert reading and reading.endswith('Microsoft.PowerShell.Utility\\Write-Output "ancestor-exit=$?"')
    result, events = exercise_review(tmp_path, [], shell_command=command, modify_after_query=changed)
    tool = _shell_result(tmp_path)
    assert f"\nexit={exit_code}\n" in tool
    assert f"ancestor-exit={'True' if exit_code == 0 else 'False'}" in tool
    assert result.verdict == verdict
    assert any(e["type"] == "review_inputs_changed" for e in events) is bool(exit_code)
    if verdict == "PASS":
        assert result.check_receipt["candidate_files"] == {"candidate.txt": hashlib.sha256(b"ready\n").hexdigest()}
    else:
        assert any(e["type"] == "report_rejected" for e in events)


@pytest.mark.parametrize("command", [
    "git status > summary.txt",
    "git status; git show --output=summary.txt HEAD",
    "git status | Select-String -Path summary.txt -Pattern 'text'",
    'git rev-parse HEAD; git show --stat HEAD | Select-String -Pattern "text"',
    "git status --porcelain; git show --stat --oneline HEAD | Out-String -Stream",
    "git show --stat --oneline HEAD | Out-String -Width 120",
    "git show --stat --oneline HEAD | Out-String > output.txt",
    "git show --stat --oneline HEAD | Out-String | Out-File output.txt",
    "git show --stat --oneline HEAD | Out-String; $x = 1",
    "git show --stat --oneline HEAD | Out-String | Select-Object -First 1",
    'git show --stat --oneline "HEAD" | Out-String',
    'git show --stat --oneline HEAD | Out-String $(Get-Date)',
    'git merge-base --is-ancestor HEAD HEAD | Out-String; echo "ancestor-exit=$?"',
    "git status\ngit branch other",
    'git show --stat --format="%h $env:PATH" HEAD',
    'git show --stat --format="%h $(Get-Date)" HEAD',
    'git show --stat --format="%h`n%s" HEAD',
    'git show --stat --format="%h ; %s" HEAD',
    'git show --format="%h %s" --output=metadata.txt HEAD',
    'git show --format="%h %s%n%an <%ae>" HEAD > metadata.txt',
    'git branch -a --format="%a %b"',
    "Get-FileHash ..\\candidate.txt -Algorithm SHA256",
    "Get-FileHash candidate.txt -Algorithm SHA256 | Out-File evidence.txt",
    "Get-FileHash candidate.txt -Algorithm MD5",
    "(Get-FileHash candidate.txt -Algorithm SHA256).ToString()",
    "git status --porcelain -- ../candidate.txt",
    "git diff HEAD forchat/review-source -- /outside/example",
    "git diff HEAD forchat/review-source --output=summary.txt -- candidate.txt",
    "git -c core.pager=pwsh log --oneline -3",
    "git -c core.pager=cat branch -d worker",
    "git -c core.pager=cat -c core.editor=cmd log --oneline",
    'echo "ancestor-exit=$?"',
    'git status; echo "ancestor-exit=$?"',
    'git merge-base --is-ancestor HEAD HEAD | Select-Object -First 1; echo "ancestor-exit=$?"',
    'git merge-base --is-ancestor HEAD HEAD; echo "ancestor-exit=True"',
    'git merge-base --is-ancestor HEAD HEAD; echo "ancestor-exit=$LASTEXITCODE"',
    'git merge-base --is-ancestor HEAD HEAD; echo "ancestor-exit=$($?; git status)"',
    'git merge-base --is-ancestor HEAD HEAD; echo "ancestor-exit=$?" > evidence.txt',
    'git merge-base --is-ancestor HEAD HEAD; echo "ancestor-exit=$?"; git add candidate.txt',
])
def test_powershell_inspection_leaves_unrecognized_shell_opaque(command):
    assert powershell_inspection(command) is None


def test_staging_in_one_checkout_preserves_only_current_sibling_receipts(tmp_path):
    from forchat.isolation import workspace_scope
    from forchat.primitives.check_receipt import bind_check_receipt
    from forchat.primitives.store import EventLog
    from forchat.tools.run_checks import run_checks
    from forchat.workflows.runtime_tool_effects import _invalidate_workspace_checks

    root = tmp_path / "project"
    author = root / ".worktrees/author"
    sibling = root / ".worktrees/reviewer"
    author.mkdir(parents=True)
    sibling.mkdir()
    (author / ".git").write_text("gitdir: ../../.git/worktrees/author\n", encoding="utf8")
    (sibling / "check.py").write_text("assert True\n", encoding="utf8")
    candidate = sibling / "view.tsx"
    candidate.write_text("original", encoding="utf8")
    scope = {"checks": [{"script": ".worktrees/reviewer/check.py"}],
             "candidate_files": [candidate.relative_to(root).as_posix()]}
    with workspace_scope(root):
        proof = bind_check_receipt(root, scope, scope, run_checks(**scope))
    assert proof is not None
    worker = SimpleNamespace(id="author", hygiene_passed=True, checks_passed=None, check_receipt=None)
    reviewer = SimpleNamespace(id="reviewer", hygiene_passed=True, checks_passed=True, check_receipt=proof)
    log = EventLog(tmp_path / "run")
    runtime = SimpleNamespace(workspace=RunWorkspace(root=root), shared_workspace=True, _lock=RLock(), log=log,
                              workers={worker.id: worker, reviewer.id: reviewer})
    try:
        _invalidate_workspace_checks(runtime, worker, "git", git_scope=".worktrees/author")
        assert reviewer.check_receipt is proof
        candidate.write_text("modified", encoding="utf8")
        reviewer.delivery = 1
        _invalidate_workspace_checks(runtime, worker, "git", git_scope=".worktrees/author")
        assert reviewer.check_receipt is None
    finally:
        log.close()


@pytest.mark.parametrize("operation, defect, keeps_receipt", [
    ("add", None, True), ("commit", None, True), ("commit_paths", None, True),
    ("add", "untracked_dependency", False), ("commit", "untracked_dependency", False),
    ("add", "unknown_binding", False), ("commit", "changed_baseline", False),
    ("add", "broad_staging", False), ("commit", "implicit_staging", False),
    ("add", "normalized_input", False), ("commit", "normalized_input", False),
    ("commit_paths", "untracked_dependency", False), ("commit_paths", "changed_baseline", False),
    ("commit_paths", "unpublished_baseline", False),
    ("commit_paths", "normalized_input", False), ("commit_paths", "deleted_path", False),
    ("commit_paths", "aliased_path", False), ("commit_paths", "glob_pathspec", False),
    ("commit_paths", "magic_pathspec", False), ("commit_paths", "extra_commit_flag", False),
])
def test_slice_index_write_keeps_only_a_current_scoped_receipt(tmp_path, operation, defect, keeps_receipt):
    from forchat.isolation import workspace_scope
    from forchat.primitives.check_receipt import bind_check_receipt
    from forchat.primitives.types import WorkerInstance
    from forchat.tools.git import git as git_tool
    from forchat.tools.run_checks import run_checks
    from forchat.workflows.runtime_tool_effects import record_tool_effects
    from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

    root = tmp_path / "project"
    root.mkdir()
    (root / "candidate.txt").write_bytes(b"base\n")
    (root / "baseline.txt").write_bytes(b"reference\n")
    (root / "verify.py").write_text("assert True\n", encoding="utf8")
    initialize_snapshot_repository(root)
    if defect == "normalized_input":
        (root / ".git/info/attributes").write_text("candidate.txt text eol=lf\n", encoding="utf8")
    factory = GitWorktreeFactory(root, root / ".worktrees")
    directory = ".worktrees/author"
    checkout = root / directory
    factory.ensure_slice(checkout, root)
    (checkout / "candidate.txt").write_bytes(b"ready\r\n" if defect == "normalized_input" else b"ready\n")
    baseline = "baseline.txt"
    if defect == "untracked_dependency":
        baseline = "untracked.txt"
        (checkout / baseline).write_bytes(b"reference\n")
    if defect == "unpublished_baseline":
        (checkout / baseline).write_bytes(b"staged reference excluded from commit\n")
        git(checkout, "add", "--", baseline)
    scope = {"checks": [{"script": f"{directory}/verify.py", "cwd": directory}],
             "candidate_files": [f"{directory}/candidate.txt"], "baseline_files": [f"{directory}/{baseline}"]}
    if operation in {"commit", "commit_paths"} and defect != "implicit_staging":
        git(checkout, "add", "--", "candidate.txt")
    log = EventLog(tmp_path / "run")
    try:
        with workspace_scope(root):
            receipt = bind_check_receipt(root, scope, scope, run_checks(**scope))
            assert receipt is not None
            command = ["add", "--", "candidate.txt"] if operation == "add" else ["commit", "-m", "deliver"]
            if operation == "commit_paths":
                selected = {"aliased_path": "./candidate.txt", "glob_pathspec": "*.txt",
                            "magic_pathspec": ":(literal)candidate.txt"}.get(defect, "candidate.txt")
                command.extend(["--", selected])
            if defect == "extra_commit_flag":
                command.insert(1, "--no-verify")
            if defect == "deleted_path":
                (checkout / "candidate.txt").unlink()
            if defect == "broad_staging":
                command = ["add", "-A"]
            if defect == "implicit_staging":
                command = ["commit", "-am", "deliver", "--no-verify"]
            result = git_tool(command, cwd=directory)
            assert not result.startswith(("错误：", "[exit code")), result
            if defect == "changed_baseline":
                (checkout / baseline).write_bytes(b"different post-command reference\n")
            binding = {} if defect == "unknown_binding" else {"slice_checkout": directory}
            worker = WorkerInstance(id="author", parent_id="root", template="owner", task="Check the slice",
                                    dispatch_preflight=binding, hygiene_passed=True,
                                    checks_passed=True, check_receipt=receipt)
            runtime = SimpleNamespace(workspace=RunWorkspace(root=root), shared_workspace=True,
                                      _lock=RLock(), log=log, workers={worker.id: worker}, worktree_factory=factory,
                                      wf=SimpleNamespace(workers={"owner": SimpleNamespace(required_review=True)}))
            record_tool_effects(runtime, worker, "git", result, {"args": command, "cwd": directory})
        assert worker.check_receipt is (receipt if keeps_receipt else None)
        assert worker.checks_passed is (True if keeps_receipt else None)
        assert worker.hygiene_passed is None
        assert [e["type"] for e in log.read()] == ["review_inputs_changed", (
            "checks_preserved" if keeps_receipt else "checks_invalidated")]
    finally:
        log.close()


@pytest.mark.parametrize("parts", [[], ["status", "--pathspec-from-file=paths"],
                                   ["status", "--short", "--untracked-files=invalid"],
                                   ["status", "--porcelain", "--", "../candidate.txt"],
                                   ["log", "--output=result.txt", "forchat/review-source"],
                                   ["log", "--all", "--oneline", "-4", "--", "../candidate.txt"],
                                   ["log", "--all", "--oneline", "-n", "--output=result.txt", "HEAD"],
                                   ["log", "-1", "--format=%H %s", "--output=result.txt"],
                                   ["log", "-1", "--format=%H", "--format=%s"],
                                   ["log", "-1", "--format=%H\n%s"],
                                   ["diff", "--ext-diff", "HEAD", "forchat/review-source"],
                                   ["diff", "HEAD", "main", "forchat/review-source", "--", "candidate.txt"],
                                   ["diff", "HEAD..main", "forchat/review-source", "--", "candidate.txt"],
                                   ["diff", "HEAD", "forchat/review-source", "--", "C:/outside/file"],
                                   ["show", "--format=%H%n%s", "--output=review.patch", "HEAD"],
                                   ["show", "--format=%H%n%s", "--ext-diff", "HEAD"],
                                   ["show", "--format=%H%n%s", "--textconv", "HEAD"],
                                   ["show", "--format=", "HEAD"], ["show", "--format=%H\n%s", "HEAD"],
                                   ["show", "--format=%H", "--format=%s", "HEAD"],
                                   ["show", "--format=" + "x" * 241, "HEAD"],
                                   ["show", "HEAD:../candidate.txt"],
                                   ["show", "HEAD:candidate.txt", "--output=review.patch"],
                                   ["rev-parse", "HEAD:candidate.txt", ":candidate.txt"],
                                   ["rev-parse", "HEAD:candidate.txt", "HEAD:/outside"],
                                   ["rev-parse", "HEAD:candidate.txt", "HEAD:other/../candidate.txt"],
                                   ["rev-parse", "HEAD:candidate.txt", "--git-path", "index"],
                                   ["branch", "-a", "-d", "unexpected"],
                                   ["branch", "--list", "--format=first", "--format=second"],
                                   ["branch", "-v", "forchat/*"],
                                   ["branch", "--list", "forchat/*", "-d", "old"],
                                   ["branch", "--list", "forchat/../*"],
                                   ["branch", "--list", "forchat/*; git branch bad"],
                                   ["worktree", "list", "--expire=now"], ["worktree", "list", "-z"],
                                   ["worktree", "add", "new-tree"], ["worktree", "remove", "old-tree"],
                                   ["worktree", "move", "old-tree", "new-tree"], ["worktree", "prune"],
                                   ["worktree", "repair"], ["worktree", "lock", "active-tree"],
                                   ["branch", "-v", "new-branch"]])
def test_unknown_git_options_remain_conservative(parts):
    assert not git_query(parts)
