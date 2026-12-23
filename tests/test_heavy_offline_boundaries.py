import copy
from threading import RLock
from types import SimpleNamespace as NS

import pytest

from forchat.heavy_browser import bind_candidate_browser
from forchat.primitives.store import EventLog
from forchat.workflows.dispatch_acceptance import prepare_cases
from forchat.workflows.dispatch_inventory import unpublished_inputs
from forchat.workflows.dispatch_paths import assign_paths
from forchat.workflows.page_check_routing import route_page_checks


def test_root_batch_returns_all_invalid_items_before_creating_any_checkout(tmp_path):
    from test_project_worktree_delivery import init_repo
    from test_worker_workflow_contracts import _workflow

    from forchat.primitives import Runtime, RunWorkspace
    from forchat.providers import FakeProvider
    from forchat.tool_bridge import build
    from forchat.worktree import GitWorktreeFactory

    project = tmp_path / "project"
    project.mkdir()
    (project / "check.py").write_text("print('ok')")
    init_repo(project, "check.py")
    (project / "draft.py").write_text("uncommitted")
    factory = GitWorktreeFactory(project, project / ".worktrees" / "run")
    runtime = Runtime(_workflow("heavy"), FakeProvider([]), tmp_path / "run", external_tools=build(),
                      workspace=RunWorkspace(root=project), worktree_factory=factory)
    candidate = {"template":"backend_lead","task":"Develop service","check_scope":{
        "checks":[{"script":"check.py"}],"candidate_files":["service.py"]}}
    try:
        parent = runtime._create_worker("root","Coordinate",parent=None,depth=0)
        result = runtime._tool_spawn_batch(parent, runtime.wf.workers["root"], {"children":[candidate,
            {"task":"missing template"}, {**candidate,"required_reads":["draft.py"]}]})
        assert "已提交 0 个" in result and "第 2 项" in result and "第 3 项" in result
        assert "draft.py" in result and "template" in result
        assert not factory.target_root.exists() and list(runtime.workers) == [parent.id]
    finally:
        runtime.log.close()


def test_dirty_or_untracked_required_files_block_preflight():
    args = {"required_reads":["plan.md"],"check_scope":{"checks":[{"script":"check.py"}]},
            "required_inputs":[{"path":"forchat-input/task/brief.json","sha256":"a"*64}]}
    assert unpublished_inputs(args, {"plan.md"}, {"plan.md"}) == ["check.py","plan.md"]


def test_frozen_handoff_has_one_path_for_input_and_required_reading(tmp_path):
    from hashlib import sha256

    from forchat.policy import Policy
    from forchat.primitives.workspace import check_declared_paths, dispatch_readings

    name = "forchat-input/task-12345678/brief.json"
    path = tmp_path / name
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"goal":"readings"}')
    digest = sha256(path.read_bytes()).hexdigest()
    template = NS(name="work", implementation_worktree=True)
    factory = NS(target_root=tmp_path / ".worktrees", available_slice=lambda target, *_: target)
    parent = NS(id="root", dispatch_preflight={})
    args = {"required_reads":[name], "required_inputs":[{"path":name,"sha256":digest}]}
    bound = assign_paths(args, factory, parent, tmp_path, template, "panel")
    assert unpublished_inputs(args, set(), set()) == []
    guard = Policy(tmp_path).check
    packet = dispatch_readings(tmp_path, bound["required_reads"], guard, [], bound["paths"])
    assert packet[name]["sha256"] == digest
    path.write_bytes(b'{}')
    assert check_declared_paths(tmp_path, bound["required_inputs"], guard, bound["paths"])
    local = assign_paths({"required_reads":["brief.json"]}, factory, parent, tmp_path, template, "panel")
    assert local["required_reads"] == [local["paths"][0] + "/brief.json"]


def test_read_only_page_review_rebinds_own_relative_check_paths(tmp_path):
    tree = ".worktrees/reviewed-page"
    reviewer = NS(implementation_worktree=False, dispatch_acceptance="review",
                  shared_check_script="checks/verify_surface.py")
    page = NS(dispatch_preflight={"slice_checkout": tree})
    args = {"required_reads": ["design/brief.md"], "check_scope": {
        "checks": [{"name": "chat", "script": "checks/verify_surface.py", "cwd": ".",
                    "args": ["--owner", "owner:page-chat"]}],
        "candidate_files": [f"{tree}/chat.tsx"], "baseline_files": [f"{tree}/package.json"],
    }}
    def bind(packet):
        return assign_paths(packet, None, page, tmp_path, reviewer, "review")

    result = bind(args)
    assert result["required_reads"] == [f"{tree}/design/brief.md"]
    assert result["check_scope"]["checks"] == [{"name": "chat", "script": f"{tree}/checks/verify_surface.py",
                                               "cwd": tree, "args": ["--owner", "owner:page-chat"]}]
    assert result["check_scope"]["candidate_files"] == args["check_scope"]["candidate_files"]
    assert "paths" not in result
    assert bind(result) == result
    assert args["check_scope"]["checks"][0]["cwd"] == "."
    with pytest.raises(ValueError, match="原切片"):
        bind({**args, "check_scope": {**args["check_scope"], "candidate_files": [".worktrees/sibling/chat.tsx"]}})
    with pytest.raises(ValueError, match="原切片"):
        bind({**args, "paths": ["src"]})


def test_worktree_binding_preserves_matching_unnamed_check_identity(tmp_path):
    project = tmp_path
    checkout = project / ".worktrees" / "page"
    (checkout / "checks").mkdir(parents=True)
    script = "checks/verify_surface.py"
    (checkout / script).write_text("print('verified')", encoding="utf8")
    tree = checkout.relative_to(project).as_posix()
    factory = NS(target_root=checkout.parent, available_slice=lambda *_: checkout)
    parent = NS(id="parent", dispatch_preflight={}, scope=[])
    template = NS(name="ui_page_lead", implementation_worktree=True)
    owner = "owner:page-chat"
    case = {"name": script, "setup": "open chat", "expected": "chat anchors present", "owners": [owner]}
    spec = {"script": script, "cwd": ".", "args": ["--owner", owner]}
    packet = {"check_scope": {"checks": [spec], "candidate_files": ["view.tsx"]}, "acceptance_cases": [case]}

    def prepare(raw):
        bound = assign_paths(raw, factory, parent, project, template, owner)
        return prepare_cases(bound, "states", parent, bound["check_scope"], project, None, [tree],
                             shared_check_script=f"{tree}/{script}")

    bound = assign_paths(packet, factory, parent, project, template, owner)
    assert bound["check_scope"]["checks"][0] == {**spec, "name": script, "script": f"{tree}/{script}", "cwd": tree}
    assert prepare(packet)["acceptance_cases"] == [case]
    assert "name" not in spec
    renamed = {**packet, "check_scope": {**packet["check_scope"], "checks": [{**spec, "name": "declared"}]}}
    assert assign_paths(renamed, factory, parent, project, template, owner)["check_scope"]["checks"][0]["name"] == "declared"
    with pytest.raises(ValueError, match="逐项覆盖"):
        prepare(renamed)
    with pytest.raises(ValueError, match="逐项覆盖"):
        prepare({**packet, "acceptance_cases": [case, {**case, "name": "unbound-browser-state"}]})


def test_cross_page_checks_accumulate_on_parent_and_invalidate_its_receipt(tmp_path):
    parent_dir = tmp_path / 'lead'
    parent_dir.mkdir()
    (parent_dir/'verify.py').write_text("print('test')")
    lead=NS(id='lead',check_scope={"checks":[{"script":"lead/verify.py","args":["base"]}],
                                 "candidate_files":["lead/root.ts"]},dispatch_preflight={},checks_passed=True,check_receipt=1)
    rt=NS(_lock=RLock(),log=EventLog(tmp_path/'journal'))
    template=NS(shared_check_script='verify.py', implementation_worktree=True)
    def args(owner):
        tree='lead/.worktrees/'+owner
        return dict(paths=[tree],dedupe_key=owner,check_scope={'checks':[{'name':'route','script':tree+'/verify.py',
                    'cwd':tree,'args':['--view','chat']}],'candidate_files':[tree+'/'+owner+'.ts']})
    try:
        for owner in ('chat','compose','compose'):
            with pytest.raises(ValueError, match="整页检查已绑定"):
                route_page_checks(rt,lead,tmp_path,'lead',template,args(owner))
        assert len(lead.check_scope['checks'])==2
        assert set(lead.check_scope['candidate_files'])=={'lead/root.ts','lead/chat.ts','lead/compose.ts'}
        assert lead.check_receipt is None and len(rt.log.query(type="integration_checks_assigned"))==2
        local=args('compose')
        local['check_scope']['checks'][0]['args'] += ['--owner','compose']
        local['acceptance_cases']=[{'name':'route','owners':['compose']}]
        saved=copy.deepcopy(lead.check_scope)
        falsely_scoped = args("compose")
        falsely_scoped["check_scope"]["checks"][0].update(name="compose-check", args=["--page", "compose"])
        falsely_scoped["acceptance_cases"] = [{"name":"compose-check","owners":["compose"]}]
        with pytest.raises(ValueError, match="单页签收.*--owner compose"):
            route_page_checks(rt,lead,tmp_path,"lead",template,falsely_scoped)
        assert lead.check_scope==saved and len(rt.log.query(type="integration_checks_assigned"))==2
        route_page_checks(rt,lead,tmp_path,'lead',template,local)
        assert lead.check_scope==saved
        local_check = {**local["check_scope"]["checks"][0], "name":"local-compose"}
        mixed = args("compose")
        mixed["check_scope"]["checks"].append(local_check)
        mixed["acceptance_cases"] = [{"name":"route","owners":["compose","chat"]},
                                     {"name":"local-compose","owners":["compose"]}]
        admitted = route_page_checks(rt,lead,tmp_path,'lead',template,mixed)
        assert admitted["check_scope"]["checks"] == [local_check]
        assert [c["name"] for c in admitted["acceptance_cases"]] == ["local-compose"]
        assert len(mixed["check_scope"]["checks"]) == 2
    finally:
        rt.log.close()


def test_unavailable_browser_candidate_never_enters_evidence_stage(monkeypatch):
    import json

    from forchat.tools._candidate_browser import navigate
    seen=[]
    def layout(raw):
        url=json.loads(raw)["url"]
        page=NS(url=url,evaluate=lambda script,arg:arg,goto=lambda *a,**kw:NS(status=404,ok=False))
        navigate(page,url)
        seen.append(url)
    tool=bind_candidate_browser({"page_layout":({},layout)})['page_layout'][1]
    with pytest.raises(ValueError, match="尚未取证：HTTP 404"):
        tool('{"url":"https://example.org/"}')
    assert not seen
