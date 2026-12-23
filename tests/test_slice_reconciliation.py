"""Host-bound dispatch, partial handoff and pre-acceptance Git ancestry."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_project_worktree_delivery import git, init_repo

from forchat.integration_ledger import inspect_team
from forchat.primitives import EventLog
from forchat.primitives.types import Report
from forchat.workflows.dispatch_paths import assign_paths, worker_tool_paths
from forchat.workflows.slice_delivery import slice_binding
from forchat.workflows.slice_reconciliation import before_integration, reconcile, record_revision
from forchat.worktree import GitWorktreeFactory


def test_candidate_read_uses_bound_tree_and_trace_keeps_invocation(tmp_path):
    from forchat.isolation import workspace_scope
    from forchat.policy import Policy
    from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
    from forchat.providers import FakeProvider
    from forchat.tool_bridge import build

    project = tmp_path / "project"
    tree = ".worktrees/demo/feature"
    (project / tree).mkdir(parents=True)
    (project / "entry.txt").write_text("other candidate", encoding="utf8")
    (project / tree / "entry.txt").write_text("assigned candidate", encoding="utf8")
    ext = build()
    wf = WorkflowDef.from_dict({"name":"fixture","entry":"review","workers":{
        "review":{"role":"inspect candidate","tools":["read","bash","verify_frontend_candidate","report"]}}},
        tmp_path, known_tools=set(ext))
    rt = Runtime(wf, FakeProvider([]), tmp_path / "run", workspace=RunWorkspace.at(project),
                 external_tools=ext, guard=Policy(project).check)
    try:
        w = rt._create_worker("review", "Inspect", parent=None, depth=0)
        w.dispatch_preflight = {"tool_directory": tree}
        prompt = rt._initial_messages(w, wf.workers["review"])[0]["content"]
        assert f"本轮文件与命令的默认目录是 {tree}" in prompt
        assert "已授权的 .worktrees 和 forchat-input 路径可在这些字段内原样使用" in prompt
        assert "相对路径从实际 cwd 解析" in prompt
        assert "使用切片默认 cwd 时，命令中直接写 src/index.ts" in prompt
        assert "artifacts/... 是宿主回执引用" in prompt
        assert "补读传 receipt，查看原图用断言 id 填 screenshot_case" in prompt
        with workspace_scope(project):
            result = rt._execute_tool(w, wf.workers["review"], {"name":"read","id":"invoke-1",
                                     "arguments":json.dumps({"path":"entry.txt"})}, [])
        assert "assigned candidate" in result and "other candidate" not in result
        call, = rt.log.query(type="tool_call")
        reply, = rt.log.query(type="tool_result")
        assert call["tool_call_id"] == reply["tool_call_id"] == "invoke-1"
        assert call["effective_path"] == tree + "/entry.txt"
    finally:
        rt.log.close()


@pytest.mark.parametrize("key", ["slice_checkout", "tool_directory"])
def test_slice_and_reviewer_resolve_file_and_directory_arguments(key):
    tree = ".worktrees/run/lead"
    binding = {key: tree}
    assert worker_tool_paths(binding, "glob", {"pattern": "**/*.ts"})["path"] == tree
    assert worker_tool_paths(binding, "read", {"path":"src/index.ts"})["path"] == tree + "/src/index.ts"
    assert worker_tool_paths(binding, "git", {"cwd":"."})["cwd"] == tree
    command = {"command": "Get-ChildItem src"}
    bound_command = {**command, "cwd": tree}
    assert worker_tool_paths(binding, "bash", command) == bound_command
    assert worker_tool_paths(binding, "bash", bound_command) == bound_command
    capture = {"path": "preview.html", "output": "evidence/capture.png"}
    bound_capture = worker_tool_paths(binding, "page_screenshot", capture)
    assert bound_capture == {"path": tree + "/preview.html", "output": tree + "/evidence/capture.png"}
    assert worker_tool_paths(binding, "page_screenshot", bound_capture) == bound_capture
    for path in ("forchat-input/task/brief.json", tree + "/src/index.ts"):
        assert worker_tool_paths(binding, "read", {"path":path})["path"] == path
    assert worker_tool_paths(binding, "run_checks", {}) == {}


def test_explicit_glob_root_preserves_workspace_relative_image_reference(tmp_path, monkeypatch):
    from importlib import import_module
    from types import SimpleNamespace

    from PIL import Image

    from forchat.isolation import workspace_scope
    from forchat.policy import Policy
    from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
    from forchat.providers import FakeProvider
    from forchat.tool_bridge import build

    project = tmp_path / "project"
    tree = ".worktrees/review"
    (project / tree).mkdir(parents=True)
    screen_dir = project / ".screenshots"
    screen_dir.mkdir()
    screen = screen_dir / "tabs.png"
    Image.new("RGB", (1, 1)).save(screen)
    (project / tree / "entry.ts").write_text("// assignment", encoding="utf8")
    browser = import_module("forchat.tools.page_screenshot")
    monkeypatch.setattr(browser, "_check_url", lambda _url: None)
    monkeypatch.setattr(browser, "_browser", lambda: "fixture-browser")
    monkeypatch.setenv("FORCHAT_VISION", "1")

    def capture(command, **_kwargs):
        output = next(arg.removeprefix("--screenshot=") for arg in command if arg.startswith("--screenshot="))
        Image.new("RGB", (8, 4), "blue").save(output)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(browser.exec_mod, "run_simple", capture)
    tools = build()
    wf = WorkflowDef.from_dict({"name": "fixture", "entry": "review", "workers": {
        "review": {"role": "inspect candidate", "tools": ["glob", "read_image", "page_screenshot", "report"]},
    }}, tmp_path, known_tools=set(tools))
    rt = Runtime(wf, FakeProvider([]), tmp_path / "run", workspace=RunWorkspace.at(project),
                 external_tools=tools, guard=Policy(project).check)
    try:
        worker = rt._create_worker("review", "Inspect", parent=None, depth=0)
        worker.dispatch_preflight = {"tool_directory": tree}
        tpl = wf.workers["review"]

        def call(name, invocation, **args):
            return rt._execute_tool(worker, tpl, {"name": name, "id": invocation, "arguments": json.dumps(args)}, [])

        with workspace_scope(project):
            default = call("glob", "default-tree", pattern="entry.ts")
            assert default.splitlines() == ["（命中 1 个文件）", str(Path(tree) / "entry.ts")]
            expected = str(Path(".screenshots") / "tabs.png")
            for index, search in enumerate((project, screen_dir)):
                result = call("glob", f"explicit-{index}", pattern="**/tabs.png", path=str(search))
                header, entry = result.splitlines()
                assert f"搜索根 {search}" in header and f"相对路径以工作区根 {project} 为基准" in header
                assert entry == expected
            assert "图片不存在" in call("read_image", "relative-to-tree", path=expected)
            image = call("read_image", "relative-to-workspace", path=str(project / expected))
            assert str(screen.resolve()) in image and not image.startswith("错误")
            captured = call("page_screenshot", "capture-in-slice", url="https://fixture.invalid")
            relative = captured.partition("图片路径：")[2].split(" ", 1)[0]
            assert relative.startswith(".screenshots/"), captured
            target = project / tree / relative
            assert target.is_file() and not (project / relative).exists()
            reopened = call("read_image", "reopen-in-slice", path=relative)
            assert reopened == f"@@IMAGE:{target}@@" and rt._image_message(reopened) is not None
    finally:
        rt.log.close()


def test_partial_returns_to_original_owner_before_checks(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "service.py").write_text("old", "utf8")
    init_repo(project, "service.py")
    base = git(project, "rev-parse", "HEAD")
    factory = GitWorktreeFactory(project, project / ".worktrees" / "test")
    lead = SimpleNamespace(id="lead", parent_id=None, dispatch_preflight={})
    log = EventLog(tmp_path / "run")
    routed = []
    def post(owner, text, **kwargs):
        routed.append((owner, kwargs))
        return True
    runtime = SimpleNamespace(worktree_factory=factory, workspace=SimpleNamespace(root=project),
                              workers={}, post_message=post, log=log)
    tpl = SimpleNamespace(name="owner", implementation_worktree=True)
    args = {"required_outputs":["service.py"], "check_scope":{"candidate_files":["service.py"],
            "checks":[{"script":"checks/verify.py","args":["service"]}]}}
    bound = assign_paths(args, factory, lead, project, tpl, "service")
    tree = bound["paths"][0]
    assert bound["required_outputs"] == [tree + "/service.py"]
    assert bound["check_scope"]["checks"][0]["cwd"] == tree
    assert args["required_outputs"] == ["service.py"]
    assert bound == assign_paths(args, factory, lead, project, tpl, "service")
    with pytest.raises(ValueError):
        assign_paths({"required_reads":["../outside"]}, factory, lead, project, tpl, "service")
    binding = slice_binding(runtime, tpl, project, bound["paths"], bound)
    assert binding["slice_base"] == base and binding["origin_branch"] == factory.branch(project)
    checkout = project / tree
    (checkout / "service.py").write_text("new", "utf8")
    git(checkout, "-c", "user.name=QA", "-c", "user.email=qa@example.org", "commit", "-qam", "update")
    head = factory.revision(checkout)
    report = Report("owner","failed","cannot sign",verdict="FAIL",unresolved=["test did not pass"])
    owner = SimpleNamespace(id="owner", parent_id=lead.id, dispatch_preflight=binding, delivery=1, report=report)
    runtime.workers = {lead.id:lead, owner.id:owner}
    log.append("checks_result", worker_id="owner", delivery=1, passed=False, failed_checks=["verify"])
    record_revision(runtime, owner, report)
    assert Report.from_dict(report.to_dict(), owner.id).slice_revision == report.slice_revision
    assert report.slice_revision["head"] == head and report.slice_revision["failed_checks"] == ["verify"]
    assert report.source_commit == ""
    assert head in before_integration(runtime, lead)
    assert head in before_integration(runtime, lead)
    assert routed == [("owner", {"sender":"lead","after_delivery":1})]
    exclusion = {"owner":"owner","head":head,"target":base,"reason":"deferred for this revision"}
    assert before_integration(runtime, lead, [{**exclusion, "target":head}])
    assert not before_integration(runtime, lead, [exclusion])
    assert not before_integration(runtime, lead)
    git(project, "merge", "--ff-only", head)
    assert not before_integration(runtime, lead)
    log.close()


def test_verified_slice_with_identical_bytes_needs_coordinator_merge(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "service.py").write_text("old", encoding="utf8")
    init_repo(project, "service.py")
    base = git(project, "rev-parse", "HEAD")
    source = tmp_path / "run"
    factory = GitWorktreeFactory(project, project / ".worktrees" / source.name)
    checkout = factory("service", ref=base).path
    (checkout / "service.py").write_text("current", encoding="utf8")
    identity = ("-c", "user.name=QA", "-c", "user.email=qa@example.invalid")
    git(checkout, *identity, "commit", "-qam", "verified slice")
    head = factory.delivery_revision(checkout, ["service.py"])
    git(project, "merge", "--squash", head)
    git(project, *identity, "commit", "-qm", "same files without the owner commit")
    target = factory.revision(project)
    assert factory.contains(base, head) and not factory.contains(head, target)
    assert git(project, "rev-parse", "HEAD^{tree}") == git(checkout, "rev-parse", "HEAD^{tree}")

    log = EventLog(source)
    lead = SimpleNamespace(id="lead", parent_id=None, dispatch_preflight={})
    checkout_path = checkout.relative_to(project).as_posix()
    binding = {"slice_checkout": checkout_path, "slice_base": base, "origin_checkout": ".",
               "origin_branch": factory.branch(project), "outputs": [f"{checkout_path}/service.py"]}
    report = Report("owner", "done", "Checked", verdict="PASS", source_commit=head)
    owner = SimpleNamespace(id="owner", parent_id=lead.id, dispatch_preflight=binding, delivery=1, report=report)
    routed = []
    runtime = SimpleNamespace(worktree_factory=factory, workspace=SimpleNamespace(root=project), log=log,
                              workers={"lead": lead, "owner": owner},
                              post_message=lambda worker_id, *args, **kwargs: routed.append(worker_id) or True)
    try:
        log.append("worker_created", worker_id=lead.id, template="backend_lead", dispatch_preflight={})
        log.append("worker_created", worker_id=owner.id, template="project_slice", parent=lead.id,
                   dispatch_preflight=binding)
        record_revision(runtime, owner, report)
        log.append("report", worker_id=owner.id, delivery=1, report=report.to_dict())
        for _ in range(2):
            problem = before_integration(runtime, lead)
            assert "请整合负责人" in problem and head in problem
        assert not routed
        reconciled, = log.query(type="slice_reconciled")
        assert (reconciled["decision"], reconciled["worker_id"]) == ("needs_merge", lead.id)
        assert not log.query(type="slice_repair_routed")

        pending = inspect_team(project, "HEAD", source)
        row, = pending["workers"]
        assert not pending["ready"] and row["decision"] == "needs_merge"
        assert row["assignee"] == lead.id and "order" not in row
        for update in ({"verdict": "FAIL"}, {"reported_head": base}, {"reported_head": None},
                       {"head": None}, {"error": "worktree binding invalid"}):
            assert reconcile(factory, target, owner.id, {**row, **update}, [])["decision"] == "return_to_owner"

        excluded = [{"owner": owner.id, "head": head, "target": target, "reason": "intentionally deferred"}]
        assert inspect_team(project, "HEAD", source, excluded)["ready"]
        assert not before_integration(runtime, lead, excluded) and not routed

        git(project, *identity, "merge", "--no-ff", "-m", "link the owner history", head)
        assert git(project, "rev-parse", "HEAD^{tree}") == git(project, "rev-parse", f"{target}^{{tree}}")
        assert factory.contains(head, factory.revision(project))
        signed = inspect_team(project, "HEAD", source)
        assert signed["ready"] and signed["workers"][0]["decision"] == "integrated"
        assert not before_integration(runtime, lead) and not routed
    finally:
        log.close()
