"""A parent's PASS must derive from an independent current delivery."""
import json
from pathlib import Path
from threading import Event

import pytest

from forchat.primitives import Runtime, WorkflowDef, WorkflowError
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks


def workflow(base, *, review="reviewer"):
    return WorkflowDef.from_dict({
        "name": "reviewed", "entry": "root", "limits": {"max_workers": 5, "max_concurrent": 2},
        "workers": {
            "root": {"role": "coordinator", "can_spawn": ["producer", "reviewer"], "required_review": review,
                     "min_children": 1, "tools": ["spawn", "send_worker", "wait_workers", "report"]},
            "producer": {"role": "producer", "tools": ["report"]},
            "reviewer": {"role": "reviewer", "tools": ["report"]},
        },
    }, base_dir=base)


def spawn(template):
    return tool_chunks([("spawn", {"template": template, "task": "Do your part.", "wait": True})])


def report(verdict="PASS"):
    return tool_chunks([("report", {"verdict": verdict, "summary": "delivered"})])


@pytest.mark.parametrize(("package", "reviewer", "unrelated"), [
    ("project-maintenance", "review", "research"),
    ("project-delivery", "verification", "cover_verification"),
    ("frontend-reconstruction", "verification", "implementation"),
])
def test_project_reviewers_can_publish_code_reviews(package, reviewer, unrelated):
    from test_worker_workflow_contracts import _workflow

    workers = _workflow(package).workers
    assert "code-review" in workers[reviewer].skills
    assert "write_artifact" in workers[reviewer].tools
    assert "code-review" not in workers[unrelated].skills


def test_heavy_source_reviewer_retains_tools_for_independent_review():
    from test_worker_workflow_contracts import _workflow

    workers = _workflow("heavy").workers
    source_review = workers["code_reviewer"]
    assert {"mcp__code_review__review_diff", "mcp__code_review__review_file", "read", "report", "write_artifact"} <= set(
        source_review.tools,
    )
    assert "code-review" not in source_review.skills
    assert workers["final_verify"].required_review == source_review.name


def test_maintenance_review_is_attached_to_its_worker_report(tmp_path):
    from test_worker_workflow_contracts import _workflow

    from forchat.primitives import EventLog
    from forchat.tool_bridge import build_skill_loader

    workflow = _workflow("project-maintenance")
    content = "Reviewed parser.py. Empty input is handled before indexing."
    script = TemplateResponder({
        "lead": [spawn("review"), report()],
        "review": [tool_chunks([("write_artifact", {"name": "code-review.md", "content": content})]), report()],
    })
    run_dir = tmp_path / "run"
    runtime = Runtime(workflow, FakeProvider(script), run_dir, skill_loader=build_skill_loader())
    try:
        root = runtime.start("Review the parser change.")
        assert root.report.verdict == "PASS"
    finally:
        runtime.log.close()

    events = list(EventLog.iter_existing(run_dir))
    artifact, = [event for event in events if event["type"] == "worker_artifact_written"]
    child = runtime.workers[artifact["worker_id"]]
    assert child.template == "review" and child.parent_id == root.id
    assert artifact["name"] == "code-review.md"
    assert (run_dir / artifact["path"]).read_text(encoding="utf-8") == content
    report_event, = [event for event in events if event["type"] == "report" and event["worker_id"] == child.id]
    assert report_event["delivery"] == artifact["delivery"]
    assert report_event["report"]["artifacts"] == [artifact["path"]]
    assert artifact["path"] not in root.report.artifacts


def follow(worker):
    return tool_chunks([("send_worker", {"worker_id": worker, "message": "Check the latest result."}),
                        ("wait_workers", {"worker_ids": [worker]})])


def exercise_required_review(directory: Path):
    responder = TemplateResponder({
        "root": [spawn("producer"), report(), spawn("reviewer"), report(),
                 follow("n002-producer"), follow("n003-reviewer"), follow("n002-producer"),
                 report(), follow("n003-reviewer"), report(),
                 report(), follow("n003-reviewer"), report()],
        "producer": [report(), report(), report()],
        "reviewer": [report("FAIL"), report(), report(), report()],
    })
    runtime = Runtime(workflow(directory), FakeProvider(responder), directory)
    assert runtime.start("Complete the first delivery").status == "done"
    # Child count alone would allow all three: missing reviewer, failed review, then a repaired candidate.
    failures = runtime.log.query(type="report_rejected")
    assert [event["reason"] for event in failures] == ["required_review"] * 3
    assert runtime.auto_resume("Check a new delivery").status == "done"
    assert len(runtime.log.query(type="report_rejected")) == 4
    assert runtime.workers["n003-reviewer"].delivery == 4


def test_review_configuration_round_trip_and_invalid_targets(tmp_path):
    original = workflow(tmp_path)
    restored = WorkflowDef.from_dict(original.to_dict(), base_dir=tmp_path)
    assert restored.workers["root"].required_review == "reviewer"
    for target in ("unknown", "root", None, {}, ""):
        with pytest.raises(WorkflowError, match="required_review"):
            workflow(tmp_path, review=target)
    broken = original.to_dict()
    broken["workers"]["reviewer"]["tools"] = []
    with pytest.raises(WorkflowError, match="report"):
        WorkflowDef.from_dict(broken, base_dir=tmp_path)


def test_pending_review_and_later_failure_override_an_earlier_pass(tmp_path):
    release = Event()
    reviewer = "n003-reviewer"
    script = TemplateResponder({
        "root": [spawn("reviewer"), tool_chunks([("spawn", {"template": "reviewer", "task": "recheck", "wait": False})]),
                 report(), tool_chunks([("wait_workers", {"worker_ids": [reviewer]})]), report(), report("FAIL")],
        "reviewer": [report(), report("FAIL")],
    })

    def respond(messages):
        if reviewer in messages[0]["content"]:
            assert release.wait(5)
        elif any("本轮交付尚未结束" in m.get("content", "") for m in messages if m.get("role") == "tool"):
            release.set()
        return script(messages)

    runtime = Runtime(workflow(tmp_path), FakeProvider(respond), tmp_path)
    root = runtime.start("Verify again before completion")
    rejected = runtime.log.query(type="report_rejected")
    assert len(rejected) == 2
    assert "尚未结束" in rejected[0]["error"] and "未通过" in rejected[1]["error"]
    assert root.report.verdict == "FAIL"


def test_parent_edit_after_review_reopens_the_gate(tmp_path):
    from forchat.primitives import RunWorkspace
    from forchat.tool_bridge import build

    definition = workflow(tmp_path)
    definition.workers["root"].tools.append("write_file")
    script = TemplateResponder({
        "root": [spawn("reviewer"), tool_chunks([("write_file", {"path": "candidate.txt", "content": "v2"})]),
                 report(), follow("n002-reviewer"), report()],
        "reviewer": [report(), report()],
    })
    runtime = Runtime(definition, FakeProvider(script), tmp_path, external_tools=build(),
                      workspace=RunWorkspace.at(tmp_path / "workspace"))
    assert runtime.start("Verify the final version").status == "done"
    assert len(runtime.log.query(type="report_rejected")) == 1
    assert runtime.log.query(type="review_inputs_changed")[0]["tool"] == "write_file"


@pytest.mark.parametrize("new_task", [None, "Review a different deliverable"])
def test_parent_restart_with_new_task_requires_fresh_review(tmp_path, new_task):
    definition = workflow(tmp_path)
    definition.workers["root"].tools.append("restart")
    restart = ("restart", {"task": new_task} if new_task else {})
    script = TemplateResponder({
        "root": [spawn("reviewer"), tool_chunks([restart]), report(), follow("n002-reviewer"), report()],
        "reviewer": [report(), report()],
    })
    runtime = Runtime(definition, FakeProvider(script), tmp_path)
    first_task = "Review the original deliverable"
    try:
        root = runtime.start(first_task)
        assert root.report.verdict == "PASS" and root.task == (new_task or first_task)
        rejected = runtime.log.query(type="report_rejected", worker_id=root.id)
        reviewer = runtime.workers["n002-reviewer"]
        if new_task:
            assert len(rejected) == 1 and rejected[0]["reason"] == "required_review"
            assert "早于本轮" in rejected[0]["error"] and reviewer.delivery == 2
        else:
            assert not rejected and reviewer.delivery == 1
    finally:
        runtime.log.close()


def test_an_accepted_review_closes_the_current_tool_batch(tmp_path):
    script = TemplateResponder({
        "root": [spawn("reviewer"), tool_chunks([
            ("report", {"verdict": "PASS", "summary": "checked"}),
            ("spawn", {"template": "producer", "task": "A late change", "wait": True}),
        ])],
        "reviewer": [report()],
    })
    runtime = Runtime(workflow(tmp_path), FakeProvider(script), tmp_path)
    assert runtime.start("Complete a reviewed delivery").status == "done"
    assert len(runtime.workers) == 2


@pytest.fixture
def scoped_review(tmp_path):
    from forchat.primitives import RunWorkspace
    from forchat.tool_bridge import build

    workspace = RunWorkspace.at(tmp_path / "workspace")
    for path in ("candidate.txt", "reference.txt"):
        (workspace.root / path).write_text("v1", encoding="utf-8")
    (workspace.root / "verify.py").write_text(
        "from pathlib import Path\n"
        "assert all(Path(path).read_text() in ('v1', 'v2') for path in ('candidate.txt', 'reference.txt'))\n",
        encoding="utf-8",
    )
    raw = workflow(tmp_path).to_dict()
    raw["limits"]["shared_workspace"] = True
    raw["workers"]["reviewer"].update(
        tools=["run_checks", "report"],
        require_checks=True,
        check_scope={
            "checks": [{"script": "verify.py"}],
            "candidate_files": ["candidate.txt"],
            "baseline_files": ["reference.txt"],
        },
    )
    return workspace, raw, build()


@pytest.mark.parametrize(("changed_file", "include_receipt"), [
    ("candidate.txt", True),
    ("reference.txt", False),
])
def test_required_review_rechecks_current_receipt_after_parent_check(tmp_path, scoped_review, changed_file, include_receipt):
    workspace, raw, tools = scoped_review
    (workspace.root / "parent_check.py").write_text(
        f"from pathlib import Path\nPath({changed_file!r}).write_text('v2')\n",
        encoding="utf-8",
    )
    raw["workers"]["root"]["tools"].append("run_checks")
    raw["workers"]["root"]["require_checks"] = True
    definition = WorkflowDef.from_dict(raw, base_dir=tmp_path, known_tools=set(tools))
    verify = tool_chunks([
        ("run_checks", {}),
        ("report", {"verdict": "PASS", "summary": "Reviewed the current files.",
                    "include_check_receipt": include_receipt}),
    ])
    script = TemplateResponder({
        "root": [
            spawn("reviewer"),
            tool_chunks([("run_checks", {"checks": [{"script": "parent_check.py"}]})]),
            report(),
            follow("n002-reviewer"),
            report(),
        ],
        "reviewer": [verify, verify],
    })
    runtime = Runtime(definition, FakeProvider(script), tmp_path / "run", workspace=workspace, external_tools=tools)
    root = runtime.start("Verify the final candidate after the parent's check.")
    assert root.report.verdict == "PASS"
    assert runtime.workers["n002-reviewer"].delivery == 2
    rejected, = runtime.log.query(type="report_rejected", worker_id=root.id)
    assert rejected["reason"] == "required_review"
    assert "验收回执已失效" in rejected["error"]


def test_scoped_pass_closes_reported_candidate_before_remaining_tool_calls(tmp_path, scoped_review):
    workspace, raw, tools = scoped_review
    raw["workers"]["reviewer"]["tools"].append("write_file")
    definition = WorkflowDef.from_dict(raw, base_dir=tmp_path, known_tools=set(tools))
    script = TemplateResponder({
        "root": [spawn("reviewer"), report()],
        "reviewer": [tool_chunks([
            ("run_checks", {}),
            ("report", {"verdict": "PASS", "summary": "Reviewed the original candidate."}),
            ("write_file", {"path": "candidate.txt", "content": "v2"}),
            ("run_checks", {}),
        ])],
    })
    runtime = Runtime(definition, FakeProvider(script), tmp_path / "run", workspace=workspace, external_tools=tools)

    root = runtime.start("Review the final candidate.")

    assert root.report.verdict == "PASS"
    assert (workspace.root / "candidate.txt").read_text(encoding="utf-8") == "v1"
    checked, = runtime.log.query(type="checks_result", worker_id="n002-reviewer")
    assert checked["passed"] is True


@pytest.mark.parametrize("changed_file", [None, "candidate.txt", "reference.txt"])
def test_final_parent_pass_requires_current_proof_used_by_reviewer(tmp_path, scoped_review, changed_file):
    workspace, raw, tools = scoped_review
    checker = "from pathlib import Path\n"
    if changed_file is not None:
        checker += f"Path({changed_file!r}).write_text('v2')\n"
    (workspace.root / "parent_check.py").write_text(checker, encoding="utf-8")
    raw["workers"]["root"]["can_spawn"].append("verification")
    raw["workers"]["root"]["tools"].extend(["run_checks", "read_worker_report"])
    raw["workers"]["root"]["require_checks"] = True
    raw["workers"]["verification"] = raw["workers"]["reviewer"]
    raw["workers"]["reviewer"] = {
        "role": "Review the candidate using an upstream check.",
        "tools": ["report"],
        "require_check_receipt": True,
    }
    definition = WorkflowDef.from_dict(raw, base_dir=tmp_path, known_tools=set(tools))
    source = {"worker_id": "n002-verification"}

    def respond(messages):
        system = messages[0]["content"]
        if "模板 verification，" in system:
            return tool_chunks([("run_checks", {}), ("report", {
                "verdict": "PASS", "summary": "Checked the candidate.", "include_check_receipt": True,
            })])
        if "模板 reviewer，" in system:
            return report()
        replies = [message["content"] for message in messages if message["role"] == "tool"]
        if not replies:
            return spawn("verification")
        if len(replies) == 1:
            return tool_chunks([("read_worker_report", source)])
        if len(replies) == 2:
            proof = json.loads(replies[-1])["check_receipt"]
            return tool_chunks([("spawn", {
                "template": "reviewer", "task": "Review with the signed input.", "wait": True,
                "required_check_receipt": {**source, "delivery": proof["delivery"], "baseline": proof["baseline"],
                                           "candidate_files": list(proof["candidate_files"])},
            })])
        if len(replies) == 3:
            return tool_chunks([("run_checks", {"checks": [{"script": "parent_check.py"}]})])
        return report("PASS" if len(replies) == 4 else "FAIL")

    runtime = Runtime(definition, FakeProvider(respond), tmp_path / "run", workspace=workspace, external_tools=tools)
    root = runtime.start("Review the final version using the required proof.")
    assert runtime.workers["n003-reviewer"].report.verdict == "PASS"
    rejected = runtime.log.query(type="report_rejected", worker_id=root.id)
    if changed_file is None:
        assert root.report.verdict == "PASS" and not rejected
    else:
        assert root.report.verdict == "FAIL"
        assert len(rejected) == 1 and rejected[0]["reason"] == "required_review"
        assert "验收回执已失效" in rejected[0]["error"]


@pytest.mark.parametrize("changed_file", [None, "candidate.txt", "reference.txt"])
def test_final_parent_pass_requires_current_nested_review(tmp_path, scoped_review, changed_file):
    workspace, raw, tools = scoped_review
    checker = "from pathlib import Path\n"
    if changed_file is not None:
        checker += f"Path({changed_file!r}).write_text('v2')\n"
    (workspace.root / "parent_check.py").write_text(checker, encoding="utf-8")
    raw["limits"]["max_concurrent"] = 3
    raw["workers"]["root"]["tools"].append("run_checks")
    raw["workers"]["root"]["require_checks"] = True
    raw["workers"]["leaf"] = raw["workers"]["reviewer"]
    raw["workers"]["reviewer"] = {
        "role": "Accept the independent verifier's conclusion.",
        "tools": ["spawn", "report"], "can_spawn": ["leaf"], "required_review": "leaf",
    }
    definition = WorkflowDef.from_dict(raw, base_dir=tmp_path, known_tools=set(tools))
    script = TemplateResponder({
        "root": [spawn("reviewer"), tool_chunks([("run_checks", {"checks": [{"script": "parent_check.py"}]})]),
                 report(), report("FAIL")],
        "reviewer": [spawn("leaf"), report()],
        "leaf": [tool_chunks([("run_checks", {}), ("report", {
            "verdict": "PASS", "summary": "Verified candidate and reference.", "include_check_receipt": True,
        })])],
    })
    runtime = Runtime(definition, FakeProvider(script), tmp_path / "run", workspace=workspace, external_tools=tools)

    root = runtime.start("Deliver the version that passed the nested review.")

    assert runtime.workers["n002-reviewer"].report.verdict == "PASS"
    assert runtime.workers["n003-leaf"].report.check_receipt
    rejected = runtime.log.query(type="report_rejected", worker_id=root.id)
    if changed_file is None:
        assert root.report.verdict == "PASS" and not rejected
    else:
        assert root.report.verdict == "FAIL"
        assert len(rejected) == 1 and rejected[0]["reason"] == "required_review"
        assert "n003-leaf" in rejected[0]["error"] and "验收回执已失效" in rejected[0]["error"]


@pytest.mark.parametrize("change", [None, "source", "baseline", "dirty-slice", "new-commit", "new-delivery",
                                    "late-child", "no-published-receipt", "no-registered-slice", "phase",
                                    "no-bound-candidate", "declared-output", "early-slice-report"])
def test_parallel_slice_report_only_preserves_an_exact_frozen_review(tmp_path, scoped_review, change):
    from types import SimpleNamespace as Record

    from test_project_worktree_delivery import git, init_repo

    from forchat.check_evidence import candidate_fingerprints
    from forchat.primitives.check_receipt import (
        check_receipt_view,
        restore_check_receipt,
        scope_baseline,
    )
    from forchat.primitives.worker_events import project_worker_events
    from forchat.workflows.review import required_review_problem
    from forchat.worktree import GitWorktreeFactory

    workspace, raw, _ = scoped_review
    project = workspace.root.resolve()
    init_repo(project, "candidate.txt")
    git(project, "add", "--", "reference.txt", "verify.py")
    git(project, "-c", "user.name=QA", "-c", "user.email=qa@example.invalid", "commit", "-qm", "Freeze check inputs")
    factory = GitWorktreeFactory(project, project / ".worktrees")
    base = factory.revision(project)
    checkout = ".worktrees/isolated"
    tree = project / checkout
    factory.ensure_slice(tree, project, base=base)
    scope = raw["workers"]["reviewer"]["check_scope"]
    candidates = candidate_fingerprints(project, scope["candidate_files"])
    baseline = scope_baseline(project, scope)
    state = {**scope, "workspace": str(project), "working_dirs": [str(project)],
             "baseline": baseline, "candidate_files": candidates}
    receipt = restore_check_receipt(project, scope, state)
    assert receipt is not None
    root = Record(id="root", depth=0, parent_id=None, template="root", delivery=1, check_receipt=receipt,
                  check_scope=scope, dispatch_preflight={}, workspace_path=str(project))
    reviewer = Record(id="review", depth=1, parent_id=root.id, template="reviewer", delivery=1,
                      check_receipt=receipt, check_scope=scope, workspace_path=str(project),
                      dispatch_preflight={} if change == "no-bound-candidate" else {"review_candidate": candidates})
    signed = None if change == "no-published-receipt" else check_receipt_view(reviewer)
    reviewer.report = Record(check_receipt=signed)
    head = base
    if change == "new-commit":
        (tree / "candidate.txt").write_text("new candidate", encoding="utf-8")
        git(tree, "-c", "user.name=QA", "-c", "user.email=qa@example.invalid", "commit", "-qam", "Change the candidate")
        head = factory.revision(tree)
    if change == "dirty-slice":
        (tree / "candidate.txt").write_text("unfinished candidate", encoding="utf-8")
    child = Record(id="producer", depth=1, parent_id=root.id, template="producer", scope=[checkout],
                   dispatch_preflight={"slice_checkout": checkout, "slice_base": base,
                                       "origin_checkout": ".", "outputs": []})
    child_report = {"verdict": "PASS", "source_commit": head,
                    "slice_revision": {"base": base, "head": head, "checkout": checkout}}
    if change == "no-registered-slice":
        child.dispatch_preflight = {}
    if change == "declared-output":
        child.dispatch_preflight["outputs"] = [f"{checkout}/candidate.txt"]
    parent_round = [{"type": "review_inputs_changed", "worker_id": root.id, "delivery": 1}] if change == "new-delivery" else []
    child_round = [{"type": "worker_done", "worker_id": child.id, "status": "done"},
                   {"type": "report", "worker_id": child.id, "report": child_report}]
    if change == "early-slice-report":
        child_round.reverse()
    review_round = [{"type": "worker_done", "worker_id": reviewer.id, "status": "done"},
                    {"type": "report", "worker_id": reviewer.id, "report": {"verdict": "PASS", "check_receipt": signed}}]
    events = [{"type": kind, "worker_id": worker.id, "parent": worker.parent_id}
              for worker in (root, reviewer, child) for kind in ("worker_created", "worker_started")]
    events += (review_round + child_round if change == "late-child" else child_round + review_round) + parent_round
    if change == "phase":
        events.append({"type": "run_resumed"})
    if change in ("source", "baseline"):
        project.joinpath("candidate.txt" if change == "source" else "reference.txt").write_text("v2", encoding="utf-8")
    template = Record(check_scope=None, required_review=None, require_delegated_pass=False, require_check_receipt=False)
    runtime = Record(workspace=workspace, worktree_factory=factory, _futures={},
                     workers={item.id: item for item in (root, reviewer, child)},
                     wf=Record(workers={"reviewer": template}))
    problem = required_review_problem(runtime, root, "reviewer", view=project_worker_events(events))
    assert bool(problem) == (change is not None), problem
