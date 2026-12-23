"""The Heavy browser gate follows the confirmed scope and browser evidence inputs."""
import json
from types import SimpleNamespace

import pytest
from test_project_worktree_delivery import git
from test_worker_workflow_contracts import _workflow

from forchat.heavy_browser_binding import (
    LEAN_VISUAL_WORKFLOW,
    attach_reviewer,
    prepare_browser_dispatch,
)
from forchat.heavy_check_scope import refresh_scope
from forchat.isolation import ProjectIsolation
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.runtime_images import vision_image_part
from forchat.project_task_workflow import verification_only
from forchat.providers import FakeProvider
from forchat.server_manager import RunManager
from forchat.tool_bridge import build
from forchat.workflows.dispatch_plan import dispatch_preflight_view
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository


@pytest.mark.parametrize(("mode", "browser_input", "frontend_child", "requires_browser"), [
    ("full", None, True, True),
    ("frontend", None, False, True),
    ("verify-only", None, True, False),
    ("verify-only", "empty-bindings", True, False),
    ("verify-only", "frozen", False, True),
    ("verify-only", "committed", True, True),
    ("verify-only", "bound", True, True),
    ("verify-only", "tracked-html", False, True),
])
def test_heavy_browser_signoff_respects_frozen_source_scope(tmp_path, monkeypatch, mode, browser_input,
                                                          frontend_child, requires_browser):
    workflow = _workflow("heavy")
    if mode == "frontend":
        workflow = workflow.select_part("frontend")
    elif mode == "verify-only":
        workflow = verification_only(workflow)

    run = tmp_path / "run"
    run.mkdir()
    workspace = RunWorkspace.at(tmp_path / "project")
    project = workspace.root
    (project / "candidate.py").write_text("RESULT = 'verified'\n", encoding="utf-8")
    plan = {
        "configs": ["tsconfig.json"], "vite_config": "vite.config.ts",
        "cases": [{"id": "main", "ready": "main", "expected": "main heading appears",
                   "steps": [{"type": "evaluate", "js": "() => Boolean(document.querySelector('main'))", "assert": True}]}],
    }
    if browser_input == "frozen":
        (run / "frontend-acceptance.json").write_text(json.dumps(plan), encoding="utf-8")
    elif browser_input == "committed":
        (project / "checks").mkdir()
        (project / "checks/frontend-acceptance.json").write_text(json.dumps(plan), encoding="utf-8")
    elif browser_input in {"bound", "empty-bindings"}:
        (run / "browser-bindings").mkdir()
        if browser_input == "bound":
            (run / "browser-bindings/n002-ui_acceptance-1.json").write_text('{"checkout":"."}', encoding="utf-8")
    elif browser_input == "tracked-html":
        (project / "index.html").write_text("<main>Browser entry</main>\n", encoding="utf-8")
    initialize_snapshot_repository(project)
    runtime = Runtime(workflow, FakeProvider([]), run, external_tools=build(), workspace=workspace,
                      worktree_factory=GitWorktreeFactory(project, project / ".worktrees"))

    def missing_receipt(_runtime, *, accept_handoffs):
        assert accept_handoffs is False
        raise ValueError("没有浏览器回执")

    monkeypatch.setattr("forchat.frontend_candidate.require_verified_candidate", missing_receipt)
    try:
        root = runtime._create_worker(workflow.entry, "Sign the checked candidate", None, 0)
        if frontend_child:
            runtime._create_worker("frontend_part", "Deliver frontend candidate", root, 1)
        if requires_browser:
            with pytest.raises(ValueError, match="没有浏览器回执"):
                refresh_scope(runtime, root, signoff=True)
        else:
            refresh_scope(runtime, root, signoff=True)
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()


def test_structural_ui_review_pins_clean_checkout_only_for_initial_delivery(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "project")
    project = workspace.root
    (project / "page.py").write_text("state = 'before'\n", encoding="utf-8")
    initialize_snapshot_repository(project)
    factory = GitWorktreeFactory(project, project / ".worktrees")
    checkout = factory.target_root / "page"
    factory.ensure_slice(checkout, project)
    page = checkout / "page.py"
    page.write_text("state = 'checked'\n", encoding="utf-8")
    git(checkout, "commit", "-qam", "Update structural page")
    expected = factory.revision(checkout)
    base = factory.revision(project)
    assert expected != base

    workflow = _workflow("heavy")
    parent = SimpleNamespace(template="ui_page_lead", dispatch_preflight={
        "slice_checkout": ".worktrees/page", "slice_base": base,
    })
    review = workflow.workers["ui_acceptance"]
    bound = prepare_browser_dispatch(parent, review, {}, project, None)
    assert bound == {"review_checkout_commit": expected,
                     "review_checkout_changes": {"base": base, "paths": ["page.py"]}}
    reviewer = SimpleNamespace(delivery=1, dispatch_preflight={**bound, "workspace": str(project),
                                                               "acceptance_cases": [{"name": "structural"}]})
    assert dispatch_preflight_view(reviewer, workspace)["review_checkout_commit"] == expected
    assert dispatch_preflight_view(reviewer, workspace)["review_checkout_changes"] == bound["review_checkout_changes"]
    reviewer.delivery = 2
    assert "review_checkout_commit" not in dispatch_preflight_view(reviewer, workspace)

    page.write_text("state = 'uncommitted'\n", encoding="utf-8")
    assert prepare_browser_dispatch(parent, review, {}, project, None) == {}


@pytest.fixture
def lean_browser_run(tmp_path):
    tools = build()
    definition = WorkflowDef.from_dict({
        "name": LEAN_VISUAL_WORKFLOW,
        "entry": "root",
        "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "coordinate", "can_spawn": ["review"], "required_review": "review",
                     "tools": ["spawn", "report"]},
            "review": {"role": "review", "tools": ["verify_frontend_candidate", "report"]},
        },
    }, base_dir=tmp_path, known_tools=set(tools))
    run = tmp_path / "run"
    run.mkdir()
    plan = {
        "configs": ["tsconfig.json"], "vite_config": "vite.config.ts", "visual_cases": ["chat"],
        "cases": [{"id": "chat", "ready": "main", "expected": "heading opens after click",
                   "steps": [{"type": "click", "selector": "button"},
                             {"type": "evaluate", "js": "() => !!document.querySelector('h1')", "assert": True}]}],
    }
    (run / "frontend-acceptance.json").write_text(json.dumps(plan), encoding="utf-8")
    return definition, tools, run, plan


@pytest.mark.parametrize("mode", ["private", "explicit-isolation", "bound-project"])
def test_lean_browser_keeps_selected_workspace_isolation(tmp_path, lean_browser_run, mode):
    definition, tools, run, _ = lean_browser_run
    manager = RunManager(tmp_path / "runs", tmp_path, lambda: FakeProvider([]),
                         external_tools_factory=lambda: tools)
    isolation = ProjectIsolation(network="none") if mode == "explicit-isolation" else None
    project = None
    if mode == "bound-project":
        project = tmp_path / "attached-project"
        project.mkdir()
    runtime = manager._build_runtime(definition, run, isolation=isolation, worktrees=False,
                                     working_directory=project, allow_host_access=project is not None)
    try:
        if project is not None:
            assert isinstance(runtime.isolation, ProjectIsolation)
            assert runtime.workspace.root == project and not runtime.allow_host_paths
        else:
            assert runtime.isolation is isolation
            assert runtime.workspace.root == run / "workspace"
        assert callable(runtime.browser_signoff)
        assert runtime.external["verify_frontend_candidate"][1] is not tools["verify_frontend_candidate"][1]
    finally:
        manager._close_runtime_job(runtime)
        runtime.scheduler.shutdown()
        runtime.log.close()


def test_lean_browser_pass_needs_current_screenshot_in_reviewer_model_context(tmp_path, monkeypatch, lean_browser_run):
    definition, tools, run, plan = lean_browser_run
    workspace = RunWorkspace.at(tmp_path / "project")
    project = workspace.root
    (project / "page.txt").write_text("candidate\n", encoding="utf-8")
    initialize_snapshot_repository(project)
    factory = GitWorktreeFactory(project, project / ".worktrees")
    commit = factory.revision(project)
    runtime = Runtime(definition, FakeProvider([]), run, external_tools=tools, workspace=workspace,
                      worktree_factory=factory)
    try:
        from forchat.frontend_candidate import bound_receipt_identity, verifier_build

        attach_reviewer(runtime)
        root = runtime._create_worker("root", "Coordinate", None, 0)
        preflight = runtime.prepare_browser_dispatch(root, definition.workers["review"], {}, project)
        assert preflight["browser_dispatch"]["candidate"] == commit
        reviewer = runtime._create_worker("review", "Check chat", root, 1, dispatch_preflight=preflight)
        path = "artifacts/candidate-fixture/receipt.json"
        identity = bound_receipt_identity({"commit": commit, "checkout": ".", "coverage": "declared_suite",
                                           "plan": plan}, verifier_build())
        receipt = {**identity, "passed": True, "file": path, "checks": [{"id": "chat", "passed": True}]}
        screenshot = b"fixture screenshot"
        monkeypatch.setattr("forchat.heavy_browser_binding.read_saved_receipt", lambda *_: receipt)
        monkeypatch.setattr("forchat.heavy_browser_binding.verified_receipt_screenshot",
                            lambda *_: (screenshot, None))
        runtime.log.append("tool_result", worker_id=reviewer.id, delivery=reviewer.delivery,
                           tool="verify_frontend_candidate", result=json.dumps({"file": path, "passed": True}))
        runtime._live_messages[reviewer.id] = [{"role": "user", "content": "看过整窗截图"}]
        with pytest.raises(ValueError, match="模型上下文.*chat"):
            runtime.browser_signoff(reviewer)
        image = vision_image_part("image/png", screenshot, preview_edge=1280)
        runtime._live_messages[reviewer.id].append({"role": "user", "content": [image]})
        assert runtime.browser_signoff(reviewer) == path
        git(project, "commit", "--allow-empty", "-m", "Move candidate")
        with pytest.raises(ValueError, match="候选.*变"):
            runtime.browser_signoff(reviewer)
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()
