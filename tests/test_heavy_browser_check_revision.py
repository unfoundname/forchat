import json
from types import SimpleNamespace as N

import pytest
from test_project_worktree_delivery import git, init_repo
from test_worker_followup import _close, _report

from forchat import heavy_browser_binding as browser
from forchat import heavy_check_scope as scope
from forchat.primitives import Runtime, WorkflowDef
from forchat.primitives.check_receipt import scope_baseline
from forchat.primitives.workspace import RunWorkspace
from forchat.providers import FakeProvider, TemplateResponder
from forchat.worktree import GitWorktreeFactory

MANIFEST = "checks/frontend-acceptance.json"
OWNER = "owner:page-details"


def _case(name, owner=OWNER, ready="#details"):
    return {"id": name, "ready": ready, "expected": "Details become visible", "owners": [owner], "steps": [
        {"type": "click", "selector": "#open-details"},
        {"type": "evaluate", "js": "() => Boolean(document.querySelector('#details'))", "assert": True},
    ]}


def _plan(*cases):
    return {"configs": ["tsconfig.json"], "vite_config": "vite.config.ts", "cases": list(cases)}


def _write(tree, plan):
    (tree / MANIFEST).write_text(json.dumps(plan), encoding="utf8")


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    (root / "checks").mkdir(parents=True)
    _write(root, _plan(_case("details"), _case("other-page", "owner:other-page")))
    (root / "checks/verify.py").write_text("print('fixture check')\n", encoding="utf8")
    init_repo(root, "checks")
    return root


def _commit(tree, message):
    git(tree, "-c", "user.name=QA", "-c", "user.email=qa@example.invalid", "commit", "-am", message)
    return git(tree, "rev-parse", "HEAD")


@pytest.mark.parametrize("page_owner", [OWNER, None])
def test_approved_browser_check_revision_rebinds_original_worker(project, tmp_path, page_owner):
    factory = GitWorktreeFactory(project, project / ".worktrees")
    checkout = factory.target_root / "frontend"
    factory.ensure_slice(checkout, project)
    rel = checkout.relative_to(project).as_posix()
    base = git(project, "rev-parse", "HEAD")
    acceptance = [{"name": "details", "setup": "Open details", "expected": "Visible details",
                   "owners": [OWNER]}]
    role = "ui_page_lead" if page_owner else "ui_acceptance"
    frozen = browser.prepare_browser_dispatch(N(template="frontend_part", dispatch_preflight={}), N(name=role),
        {"acceptance_cases": acceptance, "dedupe_key": OWNER}, project, None)["browser_dispatch"]
    bound = {"checks": [{"name": "details", "script": f"{rel}/checks/verify.py", "cwd": rel}],
             "candidate_files": [f"{rel}/{MANIFEST}"]}
    definition = WorkflowDef.from_dict({"name": "heavy", "entry": "frontend_part", "version": 1,
        "limits": {"shared_workspace": True}, "workers": {
            "frontend_part": {"role": "Coordinator", "tools": ["send_worker", "report"]},
            role: {"role": "Details reviewer", "tools": ["report"]},
        }}, base_dir=project)
    provider = FakeProvider(TemplateResponder({role: [_report("first", "FAIL"), _report("replayed", "FAIL")]}))
    run = tmp_path / "run"
    runtime = Runtime(definition, provider, run, workspace=RunWorkspace(root=project),
                      worktree_factory=factory, refresh_check_scope=scope.refresh_scope)
    context = (OWNER, base) if page_owner else None
    try:
        parent = runtime._create_worker("frontend_part", "Coordinate pages", None, 0)
        parent.status = "running"
        runtime._run_active = True
        child = runtime._create_worker(role, "Verify details", parent, 1, scope=[rel], check_scope=bound,
            dispatch_preflight={"slice_checkout": rel, "slice_base": base, "acceptance_cases": acceptance,
               "check_scope_baseline": scope_baseline(project, bound), "browser_dispatch": frozen})
        runtime._run_child_worker(child)
        _, original = browser.candidate_binding(project, run, (child.id, 1, rel), page_scope=context, dispatch=frozen)
        old_file = next((run / "browser-bindings").glob(f"{child.id}-1*.json"))
        old_bytes = old_file.read_bytes()

        _write(checkout, _plan(_case("details", ready="#app-shell"), _case("details-back"),
                               _case("other-page", "owner:other-page")))
        revision = _commit(checkout, "Correct browser entry wait and add a details check")
        arguments = {"worker_id": child.id, "message": "Replay the approved details browser steps",
                     "check_revision": revision, "after_delivery": 1}
        def send():
            return runtime._tool_send_worker(parent, definition.workers[parent.template], arguments)

        assert "批准提交必须已进入直属父 Worker" in send()
        git(project, "merge", "--ff-only", revision)
        (checkout / MANIFEST).write_text("{}", encoding="utf8")
        assert "与统筹提交不同" in send()
        git(checkout, "restore", "--", MANIFEST)
        assert child.dispatch_preflight["browser_dispatch"] == frozen
        assert "已发送" in send()
        runtime._futures[child.id].result(timeout=10)
        assert child.delivery == 2

        if page_owner:
            inherited = browser.prepare_browser_dispatch(child, N(name="ui_acceptance"), {}, project, None)
            assert inherited["browser_dispatch"]["authority"] == revision
            assert inherited["browser_dispatch"]["case_ids"] == ["details", "details-back"]

        dispatch = child.dispatch_preflight["browser_dispatch"]
        assert dispatch["authority"] == revision
        assert child.dispatch_preflight["check_scope_baseline"] == scope_baseline(project, bound)
        _, updated = browser.candidate_binding(project, run, (child.id, 2, rel), page_scope=context, dispatch=dispatch)
        assert updated["commit"] == revision
        assert [case["id"] for case in updated["plan"]["cases"]] == (
            ["details", "details-back"] if page_owner else ["details", "details-back", "other-page"])
        assert updated["plan"]["cases"][0]["ready"] == "#app-shell"
        assert dispatch["plan_sha256"] != frozen["plan_sha256"]
        assert old_file.read_bytes() == old_bytes and original["plan"]["cases"][0]["ready"] == "#details"
        events = runtime.log.iter_events()
        assigned = next(event for event in events if event["type"] == "integration_checks_assigned")
        assert assigned["binding_updates"]["browser_dispatch"] == dispatch
    finally:
        _close(runtime)

    reopened = Runtime(definition, FakeProvider([]), run, workspace=RunWorkspace(root=project),
                       worktree_factory=factory, restore=True)
    try:
        restored = reopened.workers[child.id]
        assert restored.dispatch_preflight["browser_dispatch"] == dispatch
        assert restored.dispatch_preflight["acceptance_cases"] == acceptance
    finally:
        _close(reopened)


@pytest.mark.parametrize("change, owner", [
    ("remove", None), ("transfer", None), ("transfer", OWNER), ("invalid", OWNER),
])
def test_browser_revision_cannot_remove_original_cases_or_change_owners(project, tmp_path, change, owner):
    original = _case("details")
    start = _plan(original, _case("details-back"))
    _write(project, start)
    base = _commit(project, "Freeze details contract with two assertions")
    prior = browser._browser_dispatch(base, owner, start)
    revised = [_case("details-back")]
    if change == "transfer":
        revised.append({**original, "owners": ["owner:outside"]})
    if change == "invalid":
        revised.append({**original, "steps": original["steps"][:1]})
    _write(project, _plan(*revised))
    approved = _commit(project, "Attempt to reduce frozen acceptance")
    message = "可执行断言" if change == "invalid" else "不得删减原用例或改变原职责：details"
    with pytest.raises(ValueError, match=message):
        browser.browser_check_revision(project, tmp_path, prior, approved)


def test_run_supplied_browser_contract_keeps_original_authority(project, tmp_path):
    base = git(project, "rev-parse", "HEAD")
    frozen = _plan(_case("user-contract"))
    (tmp_path / "frontend-acceptance.json").write_text(json.dumps(frozen), encoding="utf8")
    prior = browser._browser_dispatch(base, OWNER, frozen)
    _write(project, _plan(_case("user-contract", ready="#app-shell")))
    approved = _commit(project, "Update repository plan alongside user contract")
    assert browser.browser_check_revision(project, tmp_path, prior, approved) is None
