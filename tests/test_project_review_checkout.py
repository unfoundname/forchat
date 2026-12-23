"""A combined Heavy delivery registers the exact candidate reviewed in its own worktree."""
import json

import pytest

from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.project_candidate import freeze_project_candidate
from forchat.project_task_review import reviewed_candidate
from forchat.project_versions import prepare_version_record
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository
from test_project_worktree_delivery import git, init_repo
from test_worker_workflow_contracts import _workflow


@pytest.mark.parametrize("live", [True, False])
def test_nested_review_publishes_main_checkout_and_rechecks_original_baseline(tmp_path, live):
    run = tmp_path / "runs" / "project-maintenance-frozen-review"
    archive = run / "workspace"
    source = tmp_path / "project" if live else archive
    source.mkdir(parents=True)
    (source / "candidate.txt").write_text("stable", encoding="utf-8")
    (source / "reference.txt").write_text("stable", encoding="utf-8")
    (source / "verify.py").write_text(
        "from pathlib import Path\nassert Path('candidate.txt').read_bytes() == Path('reference.txt').read_bytes()\n",
        encoding="utf-8",
    )
    init_repo(source, "candidate.txt")
    git(source, "add", "--", "verify.py", "reference.txt")
    git(source, "-c", "user.name=QA", "-c", "user.email=qa@example.invalid", "commit", "-qm", "Freeze the review inputs")
    factory = GitWorktreeFactory(source, source / ".worktrees" / run.name)
    checkout = factory.target_root / "delivery"
    factory.ensure_slice(checkout, source)
    relative = checkout.relative_to(source).as_posix()

    tools = build()
    definition = WorkflowDef.from_dict({
        "name": "heavy", "version": 14, "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "Coordinate the release", "can_spawn": ["delivery_lead"],
                     "tools": ["spawn", "report"], "require_delegated_pass": True},
            "delivery_lead": {"role": "Deliver the candidate", "can_spawn": ["final_verify"],
                              "tools": ["spawn", "report"], "required_review": "final_verify",
                              "require_delegated_pass": True, "implementation_worktree": True},
            "final_verify": {"role": "Independently verify the candidate", "require_checks": True,
                             "require_dispatch_check_scope": True, "tools": ["run_checks", "report"]},
        },
    }, tmp_path, known_tools=set(tools))

    def step(tool, args):
        return tool_chunks([(tool, args)])

    def sign():
        return step("report", {"verdict": "PASS", "summary": "Verified the frozen candidate."})

    scope = {
        "checks": [{"script": f"{relative}/verify.py", "cwd": relative}],
        "candidate_files": [f"{relative}/candidate.txt"],
        "baseline_files": [f"{relative}/reference.txt"],
    }
    provider = FakeProvider(TemplateResponder({
        "root": [step("spawn", {"template": "delivery_lead", "task": "Deliver", "paths": [relative],
                                "wait": True}), sign()],
        "delivery_lead": [step("spawn", {"template": "final_verify", "task": "Verify the frozen files",
                                         "check_scope": scope, "wait": True}), sign()],
        "final_verify": [step("run_checks", {}), sign()],
    }))
    runtime = Runtime(definition, provider, run, workspace=RunWorkspace.at(source), worktree_factory=factory,
                      external_tools=tools, before_finish=freeze_project_candidate if live else None)
    (run / "workflow.json").write_text(json.dumps(definition.to_dict()), encoding="utf-8")
    assert runtime.start("Publish a checked candidate").report.verdict == "PASS"
    terminal, = runtime.log.query(type="run_finished")
    assert terminal["status"] == "done", terminal
    if live:
        frozen, = runtime.log.query(type="project_review_checkout_archived")
        assert frozen["commit"] == factory.revision(source) == factory.revision(checkout)
        assert frozen["candidate_sha256"] == terminal["candidate_sha256"]
        assert not (archive / ".worktrees").exists()

    reviewer, files, finished_at, receipt = reviewed_candidate(run)
    assert reviewer == "n003-final_verify"
    assert list(files) == ["candidate.txt"]
    assert receipt["checks"] == [{"script": "verify.py", "cwd": "."}]
    assert receipt["baseline_files"] == ["reference.txt"]
    original, = runtime.log.query(type="checks_result", worker_id=reviewer)
    assert receipt["baseline"] != original["receipt"]["baseline"]
    version_root = tmp_path / "versions"
    prepared = prepare_version_record(version_root, run, {}, {}, reviewer=reviewer, expected=files,
                                      number=1, finished_at=finished_at, receipt=receipt)
    assert prepared["reviewer_id"] == reviewer
    assert not (version_root / "versions" / run.name / ".worktrees").exists()

    if live:
        source.rename(tmp_path / "project-moved")
        assert reviewed_candidate(run) == (reviewer, files, finished_at, receipt)

    for name in ("candidate.txt", "reference.txt", "verify.py"):
        path = archive / name
        previous = path.read_bytes()
        path.write_bytes(b"substituted after review")
        with pytest.raises(ValueError, match="独立回执不一致" if live else "项目整合提交不一致"):
            reviewed_candidate(run)
        path.write_bytes(previous)


def test_full_heavy_reviews_direct_domain_commit_merged_by_root(tmp_path):
    run = tmp_path / "run"
    workspace = RunWorkspace.at(run / "workspace")
    source = workspace.root
    (source / "docs").mkdir()
    (source / "docs/surface.json").write_text('{"items":["api"]}', encoding="utf-8")
    (source / "candidate.txt").write_text("before", encoding="utf-8")
    (source / "verify.py").write_text(
        "from pathlib import Path\nassert Path('candidate.txt').read_text() == 'accepted'\n", encoding="utf-8",
    )
    initialize_snapshot_repository(source)
    factory = GitWorktreeFactory(source, source / ".worktrees" / run.name)
    baseline = factory.revision(source)
    definition = _workflow("heavy")
    scope = {"checks": [{"script": "verify.py"}], "candidate_files": ["candidate.txt"]}

    def step(tool, **args):
        return tool_chunks([(tool, args)])

    def sign(**extra):
        return step("report", verdict="PASS", summary="Verified the candidate.", **extra)

    def merge(messages):
        report = json.loads(messages[-1]["content"])
        assert report["verdict"] == "PASS" and report["check_receipt"]
        return step("git", args=["merge", "--no-edit", report["source_commit"]])

    script = TemplateResponder({
        "root": [step("write_contract", key="api", content="Expose the accepted candidate.", status="frozen", covers=["api"]),
                 step("spawn", template="backend_lead", task="Prepare candidate", check_scope=scope, wait=True),
                 step("read_worker_report", worker_id="n002-backend_lead"), merge,
                 step("spawn", template="final_verify", task="Verify candidate", check_scope=scope, wait=True), sign()],
        "backend_lead": [step("write_file", path="candidate.txt", content="accepted"),
                       step("git", args=["add", "--", "candidate.txt"]),
                       step("git", args=["commit", "-m", "Prepare accepted candidate"]),
                       step("run_checks"), sign(include_check_receipt=True)],
        "final_verify": [step("spawn", template="code_reviewer", task="Review candidate", wait=True),
                         step("run_checks"), sign(include_check_receipt=True)],
        "code_reviewer": [step("read", path="candidate.txt"), sign()],
    })

    def respond(messages):
        action = script(messages)
        return action(messages) if callable(action) else action

    runtime = Runtime(definition, FakeProvider(respond), run, workspace=workspace,
                      worktree_factory=factory, external_tools=build())
    try:
        root = runtime.start("Promote the checked candidate and sign its independent acceptance.")
        assert root.report.verdict == "PASS", root.report
        owner = runtime.workers["n002-backend_lead"]
        verifier = runtime.workers["n003-final_verify"]
        assert owner.parent_id == verifier.parent_id == root.id
        assert baseline != factory.revision(source) == owner.report.source_commit
        assert (source / "candidate.txt").read_text(encoding="utf-8") == "accepted"
        assert verifier.report.verdict == "PASS"
        receipt = verifier.report.check_receipt
        assert set(receipt["candidate_files"]) == {"candidate.txt"}
        assert receipt["checks"] == scope["checks"]
    finally:
        runtime.log.close()
