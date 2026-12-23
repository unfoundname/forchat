import json
import threading
from types import SimpleNamespace as N

import pytest

from forchat import heavy_browser_binding as browser
from forchat import heavy_check_scope as scope
from forchat.primitives.check_receipt import scope_baseline


def test_frozen_browser_owners_reject_the_integrated_gate_as_a_page(tmp_path):
    from forchat.workflows.page_check_routing import browser_owner_problem
    from forchat.workflows.runtime_batch import BatchMixin

    owner = "owner:page-chat"
    plan = {"cases": [{"id": "chat", "owners": [owner]},
                       {"id": "cross-page", "owners": [owner, "owner:page-history"]}]}
    (tmp_path / "frontend-acceptance.json").write_text(json.dumps(plan), encoding="utf8")
    page = N(name="ui_page_lead", one_per_parent=False, owner_stages={})
    runtime = BatchMixin()
    runtime.dir = tmp_path
    runtime.wf = N(name="heavy", workers={page.name: page})
    runtime.workspace = N(root=tmp_path)
    runtime.worker_context = None
    events = []
    runtime.log = N(append=lambda kind, **data: events.append((kind, data)))
    browser.attach_reviewer(runtime)

    parent = N(id="n001-frontend_part")
    parent_template = N(name="frontend_part", can_spawn=[page.name])
    args = {"template": page.name, "dedupe_key": "owner:integration-gates", "task": "Run integration gates",
            "acceptance_cases": [{"name": "all pages", "owners": ["owner:integration-gates"]}]}
    error, child = runtime._spawn_child(parent, parent_template, args, preview=True)
    assert child is None and "交 ui_acceptance" in error
    assert events[0][1]["reason"] == "foreign_browser_owner"
    assert browser_owner_problem(runtime, page, [{"owners": [owner]}]) is None
    assert browser_owner_problem(runtime, N(name="ui_acceptance"), []) is None


def test_package_move_uses_historical_rename_even_after_files_were_rewritten(monkeypatch,tmp_path):
    def git(tree,*args):
        if args[0]=="rev-list":
            return "move\n"
        assert args[-2:]==("move^","move")
        return "D\0shared/package.json\0R100\0shared/src/index.ts\0src/shared/index.ts\0"
    monkeypatch.setattr(scope,"query",git)
    remap=scope.moved_paths(tmp_path,"base","later")
    assert remap("shared/src/ipc.ts")=="src/shared/ipc.ts"
    assert remap("other/ipc.ts")=="other/ipc.ts"


def test_full_browser_binding_pins_sha_and_does_not_claim_feature_acceptance(tmp_path,monkeypatch):
    root = tmp_path/"project"
    root.mkdir()
    run = tmp_path/"run"
    run.mkdir()
    tree = root/"slice"
    tree.mkdir()
    sha=["a"*40]
    def git(directory,*args):
        if "--git-common-dir" in args:
            return str(root/".git")
        if args[:2] == ("rev-parse","HEAD"):
            return sha[0]
        return "app/electron.vite.config.ts\0app/tsconfig.web.json\0" if directory==tree else ""
    monkeypatch.setattr(browser,"query",git)
    loc=("worker",1,"slice")
    candidate,bound=browser.candidate_binding(root,run,loc)
    assert candidate==tree and bound["coverage"]=="entry_smoke" and bound["commit"]==sha[0]
    sha[0]="b"*40
    assert browser.candidate_binding(root,run,loc)[1]==bound
    assert browser.candidate_binding(root,run,("worker",2,"slice"))[1]["commit"]==sha[0]
    with pytest.raises(ValueError):
        browser.candidate_binding(root,run,("worker",1,"."))


def test_browser_plan_is_read_from_same_commit_as_the_bound_slice(tmp_path, monkeypatch):
    import json

    root = tmp_path / "project"
    tree = root / "slice"
    tree.mkdir(parents=True)
    run = tmp_path / "run"
    run.mkdir()
    main, slice_sha = "a" * 40, "b" * 40
    manifest = "checks/frontend-acceptance.json"
    plan = {"configs":["tsconfig.web.json"], "vite_config":"vite.config.web.ts", "cases":[
        {"id":"main", "expected":"shows the main region", "ready":"main",
         "steps":[{"type":"evaluate", "js":"() => Boolean(document.querySelector('main'))", "assert":True}]}]}

    def git(directory, *args):
        if "--git-common-dir" in args:
            return str(root / ".git")
        if args[:2] == ("rev-parse", "HEAD"):
            return slice_sha if directory == tree else main
        if args[0] == "ls-tree":
            return manifest + "\0"
        if args == ("show", f"{slice_sha}:{manifest}"):
            return json.dumps(plan)
        if args == ("show", f"{main}:{manifest}"):
            return json.dumps({"configs":{"dark":1280}})
        raise AssertionError(args)

    monkeypatch.setattr(browser, "query", git)
    _, binding = browser.candidate_binding(root, run, ("worker", 1, "slice"))
    assert binding["plan"] == plan
    assert binding["commit"] == slice_sha


def test_page_candidate_picks_only_its_frozen_single_owner_cases(tmp_path, monkeypatch):
    root = tmp_path / "project"
    tree = root / "slice"
    tree.mkdir(parents=True)
    run = tmp_path / "run"
    run.mkdir()
    sha = ["a" * 40]
    owner = "owner:page-chat"
    settings = "owner:page-settings"

    def git(directory, *args):
        if "--git-common-dir" in args:
            return str(root / ".git")
        if args[:2] == ("rev-parse", "HEAD"):
            return sha[0]
        if args[0] == "ls-tree":
            return ""
        raise AssertionError(args)

    def case(name, *owners):
        return {"id":name, "ready":"main", "expected":"visible",
                "steps":[{"type":"evaluate", "js":"() => Boolean(document.querySelector('main'))", "assert":True}],
                **({"owners":list(owners)} if owners else {})}

    plan = {"configs":["tsconfig.web.json"], "vite_config":"vite.config.web.ts",
            "cases":[case("chat",owner), case("settings",settings),
                     case("cross-page",owner,settings), case("full-root")]}
    monkeypatch.setattr(browser, "query", git)
    location = ("worker", 1, "slice")
    _, binding = browser.candidate_binding(root, run, location, plan, page_scope=(owner, sha[0]))
    assert binding["coverage"] == "page_scope"
    assert binding["page_owner"] == owner
    assert [c["id"] for c in binding["plan"]["cases"]] == ["chat"]
    sha[0] = "b" * 40
    _, next_binding = browser.candidate_binding(root, run, location, plan, page_scope=(owner, "a" * 40))
    assert next_binding["commit"] == sha[0]
    with pytest.raises(ValueError, match="未声明"):
        browser.candidate_binding(root, run, ("other-worker", 1, "slice"), plan,
                                  page_scope=("owner:absent", sha[0]))
    _, full = browser.candidate_binding(root, run, ("reviewer", 1, "slice"), plan)
    assert full["coverage"] == "declared_suite" and full["plan"] == plan


def _browser_contract(*rows, viewport=None):
    return {"configs": ["tsconfig.web.json"], "vite_config": "vite.config.ts", "cases": [
        {"id": name, "ready": "main", "expected": name, "owners": owners,
         "viewport": [1180, 760] if viewport is None else viewport,
         "steps": [{"type": "evaluate", "js": "() => Boolean(document.querySelector('main'))", "assert": True}]}
        for name, owners in rows
    ]}


def test_page_dispatch_fails_on_real_manifest_not_the_prose_owner(tmp_path, monkeypatch):
    owner = "owner:page-settings"
    stale, current = "a" * 40, "b" * 40
    filename = "checks/frontend-acceptance.json"
    missing_owners = _browser_contract(("settings", [owner]))
    del missing_owners["cases"][0]["owners"]
    manifests = {stale: _browser_contract(("settings", [owner]), viewport={"width": 1180, "height": 760}),
                 current: missing_owners}
    head = [stale]
    def query(tree, *args):
        if args == ("rev-parse", "HEAD"):
            return head[0]
        if args[:2] == ("ls-tree", "-r"):
            return filename + "\0"
        if args[0] == "show":
            return json.dumps(manifests[args[1].split(":")[0]])
        raise AssertionError(args)
    monkeypatch.setattr(browser, "query", query)
    parent = N(template="frontend_part", dispatch_preflight={})
    role = N(name="ui_page_lead")
    args = {"dedupe_key": owner, "acceptance_cases": [{"name": "settings", "owners": [owner]}]}
    with pytest.raises(ValueError, match="viewport 须为数组"):
        browser.prepare_browser_dispatch(parent, role, args, tmp_path, None)
    head[0] = current
    with pytest.raises(ValueError, match="未声明 owner:page-settings"):
        browser.prepare_browser_dispatch(parent, role, args, tmp_path, None)
    manifests[current] = _browser_contract(("settings", [owner]), ("switch", [owner, "owner:page-chat"]))
    frozen = browser.prepare_browser_dispatch(parent, role, args, tmp_path, None)["browser_dispatch"]
    assert frozen["case_ids"] == ["settings"]
    assert frozen["authority"] == current and frozen["owner"] == owner
    wrong = {**args, "acceptance_cases": [{"name": "switch", "owners": [owner]}]}
    with pytest.raises(ValueError, match="其他职责或整合浏览器用例：switch"):
        browser.prepare_browser_dispatch(parent, role, wrong, tmp_path, None)


def test_early_page_preflight_rejects_before_allocating_slice(tmp_path, monkeypatch):
    from forchat.workflows import runtime_batch

    runtime = runtime_batch.BatchMixin()
    runtime.workspace = N(root=tmp_path)
    role = N(name="ui_page_lead", one_per_parent=False, owner_stages={})
    runtime.wf = N(name="heavy", workers={role.name: role})
    parent = N(id="frontend", template="frontend_part", dispatch_preflight={})
    role_owner = "owner:page-settings"
    plan = _browser_contract(("foreign", ["owner:page-list"]))
    monkeypatch.setattr(browser, "query", lambda *args: "a" * 40)
    runtime.prepare_browser_dispatch = lambda *args: browser.prepare_browser_dispatch(*args, plan)
    runtime.log = N(append=lambda *args, **kw: None)
    monkeypatch.setattr(runtime_batch, "assign_paths", lambda *args, **kwargs: pytest.fail("failure assigned a checkout"))
    error, child = runtime._spawn_child(parent, N(can_spawn=[role.name]), {
        "template": role.name, "task": "Implement settings", "dedupe_key": role_owner,
        "acceptance_cases": [{"name": "settings", "owners": [role_owner]}]})
    assert child is None and "未声明 owner:page-settings" in error


def test_page_pass_requires_own_current_browser_result_and_verified_png(tmp_path, monkeypatch):
    from hashlib import sha256

    owner = "owner:page-settings"
    plan = _browser_contract(("settings", [owner]))
    base, current = "a" * 40, "b" * 40
    head = [current]
    monkeypatch.setattr(browser, "query", lambda *args: head[0])
    monkeypatch.setattr(browser, "verifier_build", lambda: "fixed-build")
    project, run = tmp_path / "project", tmp_path / "run"
    project.mkdir()
    run.mkdir()
    (run / "frontend-acceptance.json").write_text(json.dumps(plan), encoding="utf8")
    dispatch = {"owner": owner, "authority": base, "candidate": current, "case_ids": ["settings"],
                "plan_sha256": browser.plan_fingerprint(plan)}
    worker = N(id="n001-ui_acceptance", template="ui_acceptance", delivery=1,
               dispatch_preflight={"browser_dispatch": dispatch})
    events = []
    runtime = N(dir=run, workspace=N(root=project), log=N(iter_events=lambda name: iter(events)))
    filename = "artifacts/candidate-bbbbbbbbbbbb-1234abcd/receipt.json"
    report = run / filename
    report.parent.mkdir(parents=True)
    png = b"\x89PNG\r\n\x1a\n"
    result = {"file": filename, "passed": True}
    receipt = {**result, "commit": current, "checkout": ".", "coverage": "page_scope",
               "page_owner": owner, "plan_sha256": dispatch["plan_sha256"], "verifier_build": "fixed-build",
               "checks": [{"id": "settings", "passed": True, "screenshot": "image.png",
                           "image_sha256": sha256(png).hexdigest()}]}
    report.write_text(json.dumps(receipt), encoding="utf8")
    events.append({"type": "tool_result", "tool": "verify_frontend_candidate", "worker_id": "other",
                   "delivery": 1, "result": json.dumps(result)})
    with pytest.raises(ValueError, match="缺少本实例"):
        browser.require_browser_signoff(runtime, worker)
    events[0]["worker_id"] = worker.id
    with pytest.raises(ValueError, match="缺少本实例"):
        browser.require_browser_signoff(runtime, worker)
    (report.parent / "image.png").write_bytes(png)
    browser.require_browser_signoff(runtime, worker)
    head[0] = "c" * 40
    with pytest.raises(ValueError, match="派发后已经改变"):
        browser.require_browser_signoff(runtime, worker)


def test_inherited_page_reviewer_pins_own_browser_case_but_aggregate_review_stays_full(tmp_path, monkeypatch):
    root = tmp_path / "project"
    slice_tree = root / "slice"
    slice_tree.mkdir(parents=True)
    run = tmp_path / "run"
    run.mkdir()
    base, head = "a" * 40, ["b" * 40]
    owner = "owner:page-chat"

    def query(project, *args):
        if "--git-common-dir" in args:
            return str(root / ".git")
        if args == ("rev-parse", "HEAD"):
            return head[0] if project == slice_tree else base
        raise AssertionError(args)

    def case(name, owners):
        return {"id":name, "ready":"main", "expected":name, "owners":owners,
                "steps":[{"type":"evaluate", "js":"() => true", "assert":True}]}
    plan = {"configs":["tsconfig.web.json"], "vite_config":"vite.config.web.ts",
            "cases":[case("chat",[owner]), case("settings",["owner:page-settings"]),
                     case("cross-page",[owner,"owner:page-settings"])]}
    # A leaf process restores the persisted dispatch, without a parent runtime object.
    targeted = N(template="ui_acceptance", delivery=1, parent_id="page-author",
                 dispatch_preflight={"tool_directory":"slice",
                    "review_parent":{"template":"ui_page_lead","slice_base":base},
                    "acceptance_cases":[{"owners":[owner]}]})
    signed = N(template="ui_acceptance",delivery=1,parent_id="frontend-lead",
               dispatch_preflight={"review_parent":{"template":"frontend_part"},
                                   "acceptance_cases":[{"owners":[owner]}]})
    runtime = N(wf=N(name="heavy"),worker_context=None,workers={"independent":targeted,"overall":signed})
    monkeypatch.setattr(browser, "query", query)
    browser.attach_reviewer(runtime)

    def bind(worker):
        with runtime.worker_context(worker):
            return browser.candidate_binding(root,run,browser.review_location.get(),plan,
                                             page_scope=browser.review_page_scope.get())

    tree, proof = bind("independent")
    assert tree == slice_tree and proof["coverage"] == "page_scope"
    assert proof["page_owner"] == owner and [c["id"] for c in proof["plan"]["cases"]] == ["chat"]
    assert proof["commit"] == head[0]
    head[0] = "c" * 40
    assert bind("independent")[1] == proof
    assert bind("overall") == (root,{"checkout":".","commit":base,"coverage":"declared_suite","plan":plan})


def test_replacement_reuses_host_manifest_and_refuses_new_candidate_head(tmp_path, monkeypatch):
    root, run = tmp_path / "project", tmp_path / "run"
    checkout = root / ".worktrees" / "page"
    checkout.mkdir(parents=True)
    run.mkdir()
    tree = checkout.relative_to(root).as_posix()
    head = ["a" * 40]

    def git(project, *args):
        if "--git-common-dir" in args:
            return str(root / ".git")
        assert project == checkout and args == ("rev-parse", "HEAD")
        return head[0]

    monkeypatch.setattr(browser, "query", git)
    plan = {"configs": ["tsconfig.web.json"], "vite_config": "vite.config.ts", "cases": [
        {"id": "chat", "expected": "renders", "ready": "main",
         "steps": [{"type": "evaluate", "js": "() => true", "assert": True}]},
    ]}
    old = N(id="review", delivery=2, dispatch_preflight={"tool_directory": tree})
    _, saved = browser.candidate_binding(root, run, (old.id, old.delivery, tree), plan)
    pin = browser.reviewer_replacement_binding(root, run, old)["browser_binding_source"]
    next_location = ("replacement", 1, tree, pin)
    _, recovered = browser.candidate_binding(root, run, next_location, {"new_plan": "unused"})
    assert recovered == saved
    assert (run / "browser-bindings" / "replacement-1.json").is_file()

    head[0] = "b" * 40
    with pytest.raises(ValueError, match="浏览器候选提交已变化"):
        browser.reviewer_replacement_binding(root, run, old)
    with pytest.raises(ValueError, match="浏览器候选提交已变化"):
        browser.candidate_binding(root, run, next_location, plan)


def test_unapproved_check_changes_cannot_refresh_a_layout_receipt(tmp_path,monkeypatch):
    tree=tmp_path/"slice"
    tree.mkdir()
    (tree/"verify.py").write_text("print('modified check')")
    worker=N(id="worker",delivery=1,check_receipt="old",
             check_scope={"checks":[{"name":"test","script":"slice/verify.py","cwd":"slice"}],
                          "candidate_files":["slice/pkg/src/file.ts"]},
             dispatch_preflight={"slice_base":"base","slice_checkout":"slice"})
    runtime=N(workspace=N(root=tmp_path),_lock=threading.RLock())
    monkeypatch.setattr(scope,"moved_paths",lambda *_:lambda path:path.removeprefix("pkg/"))
    monkeypatch.setattr(scope,"query",lambda repo,*args:"verify.py\0" if args[0]=="ls-tree" else "approved")
    monkeypatch.setattr(scope,"git_at",lambda repo,*args,**kw:N(returncode=int(args[0]=="diff")))
    with pytest.raises(ValueError,match="统筹提交不同"):
        scope.migrate_scope(runtime,worker)
    assert worker.check_scope["candidate_files"]==["slice/pkg/src/file.ts"]
    assert worker.check_receipt=="old"


def test_merged_coordinator_check_update_rebinds_child_without_renames(tmp_path):
    from test_project_worktree_delivery import git, init_repo

    root = tmp_path / "project"
    root.mkdir()
    original = root / "verify.py"
    original.write_text("print('initial check')", encoding="utf8")
    init_repo(root, "verify.py")
    git(root, "config", "user.name", "QA")
    git(root, "config", "user.email", "qa@example.invalid")
    base = git(root, "rev-parse", "HEAD")
    tree = root / "slice"
    git(root, "worktree", "add", "--detach", str(tree), base)
    binding = {"checks": [{"name": "test", "script": "slice/verify.py", "cwd": "slice"}],
               "candidate_files": ["slice/file.ts"]}
    previous = scope_baseline(root, binding)
    worker = N(id="worker", template="ui_page_lead", delivery=1, checks_passed=True, check_receipt="old",
               check_scope=binding, dispatch_preflight={"slice_base": base, "slice_checkout": "slice",
                                                        "check_scope_baseline": previous, "outputs": ["slice/file.ts"]})
    events = []
    workflow = N(workers={worker.template: N(dispatch_acceptance="states")})
    rt = N(wf=workflow, workspace=N(root=root), _lock=threading.RLock(),
           log=N(append=lambda k, **v: events.append((k, v))))
    original.write_text("print('approved repair')", encoding="utf8")
    git(root, "commit", "-am", "Repair verification fixture")
    approved = git(root, "rev-parse", "HEAD")
    git(tree, "restore", "--source", approved, "--", "verify.py")
    scope.migrate_scope(rt, worker)
    assert worker.dispatch_preflight["check_scope_baseline"] == previous
    assert worker.check_receipt == "old"

    git(tree, "restore", "--", "verify.py")
    git(tree, "merge", "--ff-only", approved)
    scope.migrate_scope(rt, worker)
    assert worker.dispatch_preflight["check_scope_baseline"] == scope_baseline(root, binding) != previous
    assert worker.dispatch_preflight["outputs"] == ["slice/file.ts"]
    assert worker.dispatch_preflight["slice_base"] == base
    assert worker.check_receipt is None and worker.checks_passed is None
    assert [event for event, _ in events] == ["integration_checks_assigned"]


def test_parent_rebinds_original_page_on_followup_only_after_approving_check_commit(tmp_path):
    from test_project_worktree_delivery import git, init_repo
    from test_worker_followup import _close, _report

    from forchat.primitives import Runtime, WorkflowDef
    from forchat.primitives.workspace import RunWorkspace
    from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
    from forchat.tool_bridge import build
    from forchat.worktree import GitWorktreeFactory

    repo = tmp_path / "project"
    repo.mkdir()
    (repo / "checks").mkdir()
    script = "checks/verify_surface.py"
    (repo / script).write_text("print('initial check')\n", encoding="utf8")
    manifest = "checks/frontend-acceptance.json"
    (repo / manifest).write_text('{"cases":[{"id":"groups-create-member","owners":["owner:ui-group"]}]}', encoding="utf8")
    init_repo(repo, "checks")
    base = git(repo, "rev-parse", "HEAD")
    factory = GitWorktreeFactory(repo, repo / ".worktrees")
    parent_tree = factory.target_root / "frontend"
    child_tree = parent_tree / ".worktrees" / "groups"
    factory.ensure_slice(parent_tree, repo)
    factory.ensure_slice(child_tree, parent_tree)
    parent_checkout, child_checkout = [tree.relative_to(repo).as_posix() for tree in (parent_tree, child_tree)]
    check = {"name": "verify-surface", "script": f"{child_checkout}/{script}",
             "cwd": child_checkout, "args": ["--owner", "owner:ui-group"]}
    binding = {"checks": [check], "candidate_files": [f"{child_checkout}/GroupsPage.tsx"]}
    cases = [{"name": check["name"], "setup": "Create a group", "expected": "Group appears", "owners": ["owner:ui-group"]}]
    previous = scope_baseline(repo, binding)
    tools = build()
    workflow = WorkflowDef.from_dict({"name": "heavy", "version": 1, "entry": "frontend_part",
        "limits": {"shared_workspace": True}, "workers": {
            "frontend_part": {"role": "Coordinator", "tools": ["send_worker", "report"]},
            "ui_page_lead": {"role": "Page owner", "tools": ["run_checks", "report"], "require_checks": True},
        }}, base_dir=repo, known_tools=set(tools))
    provider = FakeProvider(TemplateResponder({"ui_page_lead": [
        _report("original", "FAIL"), tool_chunks([("run_checks", {})]),
        tool_chunks([("report", {"summary": "resumed", "verdict": "PASS",
            "case_results": {"verify-surface": {"status": "passed", "observation": "Group owner check passed"}}})]),
    ]}))
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=RunWorkspace(root=repo),
                      worktree_factory=factory, refresh_check_scope=scope.refresh_scope, external_tools=tools)
    try:
        parent = runtime._create_worker("frontend_part", "Coordinate pages", None, 0, scope=[parent_checkout],
                                        dispatch_preflight={"slice_checkout": parent_checkout, "slice_base": base})
        parent.status = "running"
        runtime._run_active = True
        child = runtime._create_worker("ui_page_lead", "Deliver groups", parent, 1, scope=[child_checkout],
                                       check_scope=binding, dispatch_preflight={"slice_checkout": child_checkout,
                                       "slice_base": base, "check_scope_baseline": previous,
                                       "acceptance_cases": cases, "acceptance_owner": "owner:ui-group"})
        runtime._run_child_worker(child)
        (child_tree / script).write_text("import sys\nassert sys.argv[1:] == ['--owner', 'owner:ui-group']\n", encoding="utf8")
        (child_tree / "GroupsPage.tsx").write_text("export const GroupsPage = () => null;\n", encoding="utf8")
        git(child_tree, "add", "--", "GroupsPage.tsx")
        git(child_tree, "-c", "user.name=QA", "-c", "user.email=qa@example.invalid", "commit", "-am", "Repair check")
        revision = git(child_tree, "rev-parse", "HEAD")
        arguments = {"worker_id": child.id, "message": "Run the original group check again",
                     "check_revision": revision, "after_delivery": 1}
        def send(args):
            return runtime._tool_send_worker(parent, workflow.workers[parent.template], args)

        assert send(arguments).startswith("错误"), "a child-only commit cannot update a frozen check"
        git(parent_tree, "merge", "--ff-only", revision)
        assert send({**arguments, "after_delivery": 2}).startswith("错误")
        assert child.dispatch_preflight["check_scope_baseline"] == previous
        assert "已发送" in send(arguments)
        runtime._futures[child.id].result(timeout=10)

        assert child.delivery == 2 and child.report.summary == "resumed"
        assert set(runtime.workers) == {parent.id, child.id}
        assert child.scope == [child_checkout] and child.check_scope["checks"] == [check]
        assert f"{child_checkout}/{manifest}" in child.check_scope["baseline_files"]
        assert child.dispatch_preflight["acceptance_cases"] == cases
        assert child.dispatch_preflight["check_scope_baseline"] == scope_baseline(repo, child.check_scope) != previous
        assert child.report.check_receipt["delivery"] == 2
        assert child.report.check_receipt["baseline"] == child.dispatch_preflight["check_scope_baseline"]
    finally:
        _close(runtime)
