"""A requirement must keep its promised outcomes from dispatch to final review."""
import shutil
import sys
from copy import deepcopy

import pytest
from _support import git
from test_requirement_driven import (
    FLOW,
    WORKFLOWS,
    _case,
    _collect,
    _dispatch,
    _report,
    _responder,
    _scope,
    _write_and_commit,
)

from forchat.primitives import Replay, Runtime, RunWorkspace, WorkflowDef, WorkflowError
from forchat.providers import FakeProvider, tool_chunks
from forchat.run_definition import load_definition
from forchat.tool_bridge import build
from forchat.workflows.dispatch_plan import integration_cases, prepare_batch, resolve_assignment
from forchat.workflows.slice_check_scope import bind_slice_check_plan
from forchat.workflows.slice_reconciliation import before_integration
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository


def _workflow():
    return load_definition(WORKFLOWS / FLOW / "workflow.json")


def _specs(runtime, worker):
    return {spec["function"]["name"]: spec["function"]["parameters"]
            for spec in runtime._tool_specs(runtime.wf.workers[worker.template], worker)}


def exercise_first_dispatch(tmp_path):
    project = tmp_path/"project"
    project.mkdir()
    flow = _workflow()
    runtime = Runtime(flow, FakeProvider([]), tmp_path/"run", workspace=RunWorkspace.at(project),
                      external_tools=build())
    root = runtime._create_worker("root", "Produce a joined result", None, 0)
    runtime._root_id = root.id
    runtime._bind_worker_workspace(root)
    tpl = flow.workers["root"]
    assert flow.version == 5 and tpl.require_acceptance_plan and tpl.defer_acceptance
    assert WorkflowDef.from_dict(flow.to_dict(), WORKFLOWS/FLOW, known_tools=set(runtime.external)).workers[
        "root"].require_acceptance_plan
    specs = _specs(runtime, root)
    assert "run_checks" in specs and "bash" in specs
    assert "acceptance_cases" in specs["dispatch"]["properties"]
    assert "shared" in specs["dispatch"]["properties"]
    assert "from_commit" in specs["dispatch"]["properties"]

    # Without an initial promise the implementation could select its own
    # acceptance target once it knew what worked.
    task = {"children":[_dispatch("export"), _dispatch("import")]}
    with pytest.raises(ValueError, match="主需求"):
        prepare_batch(runtime, root, tpl, {"children":[{"task":"missing goals"}]})
    assert "先用 spawn_batch" in bind_slice_check_plan(runtime, root, tpl, {
        "check_scope":_scope("weak","file.txt"), "acceptance_cases":[_case("weak")]})
    assert not root.dispatch_preflight and len(runtime.workers) == 1
    cases = [_case("roundtrip"), _case("empty",visual=True)]
    task["acceptance_cases"] = cases
    task["children"][0]["acceptance_cases"] = ["empty",_case("local")]
    resolved, plan = prepare_batch(runtime, root, tpl, task)
    assert resolve_assignment(resolved[0],root,plan)["acceptance_cases"] == [cases[1],_case("local")]
    assert resolved[1]["acceptance_cases"] == [_case("import")]
    assert task["children"][0]["acceptance_cases"][0] == "empty"
    assert plan["acceptance_cases"] == cases
    padded = deepcopy(task)
    padded["acceptance_cases"][0]["required_image"] = ""
    padded["acceptance_cases"][0]["note"] = ""
    padded["children"][1]["acceptance_cases"][0]["required_image"] = ""
    padded["children"][1]["acceptance_cases"][0]["note"] = "   "
    plain, same_plan = prepare_batch(runtime, root, tpl, padded)
    assert same_plan == plan and plain == resolved
    assert padded["acceptance_cases"][0]["required_image"] == ""
    assert padded["children"][1]["acceptance_cases"][0]["note"] == "   "
    with pytest.raises(ValueError, match="第 2 项.*note"):
        prepare_batch(runtime, root, tpl, dict(task, acceptance_cases=[cases[0], dict(cases[1], note="extra")]))
    with pytest.raises(ValueError, match="第 1 项.*expected"):
        prepare_batch(runtime, root, tpl, dict(task, acceptance_cases=[dict(cases[0], expected="")]))
    assert not root.dispatch_preflight
    assert "已提交 0 个" in runtime._tool_spawn_batch(root, tpl, task)
    assert not root.dispatch_preflight  # no allocated tree, so a bad first attempt does not bind
    with pytest.raises(ValueError):
        prepare_batch(runtime, root, tpl, {**task,"acceptance_cases":[cases[0],cases[0]]})
    with pytest.raises(ValueError,match="unknown"):
        resolve_assignment({"acceptance_cases":["unknown"]},root,plan)

    root.dispatch_preflight = plan
    repeated, continuation = prepare_batch(runtime, root, tpl, {"mode": "develop", "children": [_dispatch("import")]})
    assert repeated[0]["task"] == _dispatch("import")["task"] and continuation is None
    with pytest.raises(ValueError, match="首次派工"):
        prepare_batch(runtime, root, tpl, {"mode": "verify", "children": [_dispatch("import")]})
    next_fields = _specs(runtime, root)["dispatch"]["properties"]
    assert _specs(runtime, root) == specs
    assert "shared" not in _specs(runtime, root)["dispatch"]["required"]
    assert "from_commit" in next_fields
    assert "acceptance_cases" in next_fields["children"]["items"]["properties"]
    assert integration_cases(tpl, root, None) == cases
    assert integration_cases(tpl, root, [_case("new")]) == [*cases, _case("new")]
    with pytest.raises(ValueError, match="冻结"):
        integration_cases(tpl, root, [dict(cases[0], expected="weakened")])
    with pytest.raises(ValueError, match="固定"):
        prepare_batch(runtime, root, tpl, dict(task,acceptance_cases=[_case("late")]))
    assert "check_scope" in specs["run_checks"]["properties"]
    assert not specs["run_checks"]["required"]
    runtime.log.close()


def test_flag_is_explicit_and_old_snapshots_keep_their_contract(tmp_path):
    raw = _workflow().to_dict()
    raw["version"] = 1
    del raw["workers"]["root"]["defer_acceptance"]
    del raw["workers"]["root"]["coordination_only"]
    del raw["workers"]["root"]["require_acceptance_plan"]
    tools = build()
    legacy = WorkflowDef.from_dict(raw, WORKFLOWS/FLOW,known_tools=set(tools))
    runtime = Runtime(legacy,FakeProvider([]),tmp_path/"run",workspace=RunWorkspace.at(tmp_path),external_tools=tools)
    root = runtime._create_worker("root","legacy",None,0)
    assert "acceptance_cases" not in _specs(runtime,root)["dispatch"]["properties"]
    assert "acceptance_cases" in _specs(runtime,root)["run_checks"]["properties"]
    assert prepare_batch(runtime,root,legacy.workers["root"],{"children":[_dispatch("a"),_dispatch("b")]})[1] is None
    for worker, value in (("root","true"),("work",True),("reviewer",True)):
        invalid = deepcopy(raw)
        invalid["workers"][worker]["require_acceptance_plan"] = value
        with pytest.raises(WorkflowError, match="require_acceptance_plan"):
            WorkflowDef.from_dict(invalid, WORKFLOWS/FLOW, known_tools=set(tools))
    runtime.log.close()


def test_plan_recovers_from_child_event_before_parent_checkpoint(tmp_path):
    flow = _workflow()
    location = tmp_path/"run"
    workspace = RunWorkspace.at(tmp_path)
    runtime = Runtime(flow,FakeProvider([]),location,workspace=workspace)
    root = runtime._create_worker("root","Make the whole task",None,0)
    runtime._root_id = root.id
    runtime._save_worker_state(root,[{"role":"user","content":"start"}],0,False)
    _, plan = prepare_batch(runtime,root,flow.workers["root"],{"children":[_dispatch("input")]})
    child = runtime._create_worker("work","input",root,1,parent_plan=plan,
                                   dispatch_preflight={"work_id":"root/input","acceptance_cases":[_case("input")]})
    runtime._create_worker("work","output",root,1,parent_plan={"acceptance_cases":[_case("wrong")]})
    assert runtime.log.query(type="worker_created", worker_id=child.id)[0]["parent_plan"] == plan
    assert sum("parent_plan" in event for event in runtime.log.query(type="worker_created")) == 1
    runtime.log.close()
    restored = Runtime(flow,FakeProvider([]),location,workspace=workspace,restore=True)
    assert restored.workers[root.id].dispatch_preflight == plan
    assert restored.workers[child.id].dispatch_preflight["work_id"] == "root/input"
    restored.log.close()


@pytest.mark.skipif(not shutil.which("git") or sys.platform != "win32", reason="Windows isolated Git worktrees")
def test_parallel_fixture_can_merge_before_dependency_but_final_check_uses_real_code(tmp_path, monkeypatch):
    from threading import Event

    target = tmp_path/"project"
    target.mkdir()
    initialize_snapshot_repository(target, empty=True)
    factory = GitWorktreeFactory(target, target/".worktrees"/"validation")
    source_case = {"name":"load","setup":"Load the included dataset.","expected":"Read 3 and 4."}
    end_case = {"name":"total","setup":"Run the actual entry.","expected":"The total is 7."}
    extra = {"name":"empty","setup":"Use an empty source.","expected":"Total is 0."}
    first = _dispatch("display")
    second = {**_dispatch("input"),"acceptance_cases":["load"]}
    scope = {"candidate_files":["display.py","source.py"],
             "checks":[{"name":c["name"],"script":"test_"+c["name"]+".py"} for c in (source_case,end_case,extra)]}
    results = {c["name"]:{"status":"passed","observation":c["expected"]} for c in (source_case,end_case,extra)}
    passed = ("report",{"verdict":"PASS","case_results":results,"summary":"Verified the integrated entry."})
    collect, options = _collect("n002-work","n003-work")
    common = "import sys\nsys.dont_write_bytecode=True\n"
    scripted = {
        "n001-root":[
            [("spawn_batch",{"acceptance_cases":[source_case,end_case],"children":[first,second]})],
            [(collect,{**options,"until":"any"})],
            [_collect("n003-work")],
            [("run_checks",{"check_scope":scope,"acceptance_cases":[extra]})],
            [("spawn_batch",{"children":[{"template":"reviewer","task":"Review the real result."}],"wait":True})],
            [passed]],
        "n002-work":[
            _write_and_commit("display",{
                "display.py":"def total(data=None):\n    if data is None:\n        from source import load\n        data=load()\n    return sum(data)\n",
                "test_display.py":common+"from pathlib import Path\nassert not Path('source.py').exists()\n"
                                       "from display import total\nassert total([1,2])==3\n",
                "test_total.py":common+"from display import total\nassert total()==7\n",
                "test_empty.py":common+"from display import total\nassert total([])==0\n"}),
            [("run_checks",{"check_scope":_scope("display","display.py")})],[_report("display")]],
        "n003-work":[
            _write_and_commit("input",{
                "source.py":"def load():\n    return [3,4]\n",
                "test_load.py":common+"from source import load\nassert load()==[3,4]\n"}),
            [("run_checks",{"check_scope":_scope("load","source.py")})],[_report("load")]],
        "n004-reviewer":[[("run_checks",{})],[passed]],
    }
    next_call = _responder(scripted)
    ready, release = Event(), Event()
    def respond(messages):
        system = messages[0]["content"]
        if "你的 worker id 是 n003-work" in system:
            ready.set()
            if not release.wait(60):
                return tool_chunks([("report",{"verdict":"FAIL","summary":"No early merge"})])
        if "你的 worker id 是 n001-root" in system and len(scripted["n001-root"]) == 4:
            if ready.wait(10) and (target/"display.py").is_file() and not (target/"source.py").exists():
                release.set()
            else:
                raise AssertionError("first result was not merged independently")
        return next_call(messages)

    rt = Runtime(_workflow(),FakeProvider(respond),tmp_path/"evidence",workspace=RunWorkspace.at(target),
                 worktree_factory=factory,external_tools=build())
    try:
        root = rt.start("Sum readings from the source")
        failures = [(e["type"], e.get("detail"), e.get("reason"),e.get("error")) for e in rt.log.read()
                    if e["type"] in {"tool_error","worker_error","spawn_rejected","report_rejected","tool_denied"}]
        assert not failures, failures
        assert root.report and root.report.verdict=="PASS" and release.is_set()
        assert not any(scripted.values())
        events = rt.log.read()
        workers = rt.workers
        assert workers["n002-work"].scope != workers["n003-work"].scope
        assert workers["n003-work"].dispatch_preflight["acceptance_cases"] == [source_case]
        assert workers["n004-reviewer"].dispatch_preflight["acceptance_cases"] == [source_case,end_case,extra]
        notice, = [row for row in rt.log.query(type="fanout_nudge", worker_id=root.id)
                   if row.get("reason") == "partial_assignment"]
        assert notice["unmatched"] == ["total"]
        batch = next(e for e in rt.log.iter_events("tools")
                     if e["type"] == "tool_result" and e["tool"] == "spawn_batch" and e["worker_id"] == root.id)
        assert "total" in batch["result"] and "异名" in batch["result"]
        def event_index(name,worker):
            return next(i for i,item in enumerate(events) if item["type"]==name and item.get("worker_id")==worker)
        assert event_index("worker_done","n002-work") < event_index("slice_merged",root.id)
        assert event_index("slice_merged",root.id) < event_index("worker_done","n003-work")
        assert event_index("checks_result",root.id) < event_index("worker_started","n004-reviewer")
        assert len(rt.log.query(type="slice_merged")) == 2
        nodes = {n["id"]:n for n in Replay(rt.log).graph()["nodes"]}
        assert [n.get("workId") for n in nodes.values() if n.get("workKind") != "inspection"] == [
            "root", "root/display", "root/input"]
        assert nodes["n004-reviewer"]["workId"] == "root/@review-reviewer"
        assert nodes["n004-reviewer"]["reviewOf"] == root.id
        cases = nodes[root.id]["acceptanceCases"]
        assert [(c["name"],c["stage"]) for c in cases]==[("load","dispatch"),("total","dispatch"),("empty","integration")]
        assert all(c["reportedStatus"]=="passed" for c in cases)
        assert not any("workspace" in c for c in cases)
        assert all(c["stage"]=="review" for c in nodes["n004-reviewer"]["acceptanceCases"])
        integrated = factory.revision(target)
        positions = factory.merged_positions(integrated)
        verified = {}
        assert not before_integration(rt, root, verified=verified)
        assert verified == {w.id:(integrated,w.report.source_commit) for w in workers.values() if w.template=="work"}
        for w in (workers["n002-work"],workers["n003-work"]):
            checkout = target / w.dispatch_preflight["slice_checkout"]
            assert positions[checkout] == (w.report.source_commit,w.dispatch_preflight["slice_branch"])
        with monkeypatch.context() as compat:
            compat.setattr(GitWorktreeFactory, "merged_positions", lambda *_:{})
            assert not before_integration(rt,root)
        git(checkout, "commit","--allow-empty","-qm","late change")
        assert checkout not in factory.merged_positions(integrated)
        assert before_integration(rt,root)
    finally:
        release.set()
        rt.log.close()


@pytest.mark.skipif(not shutil.which("git"), reason="Git required")
def test_bad_sibling_and_repeated_assignment_leave_other_owners_intact(tmp_path,monkeypatch):
    project = tmp_path/"project"
    project.mkdir()
    (project/"product.txt").write_text("base")
    initialize_snapshot_repository(project)
    factory = GitWorktreeFactory(project,project/".worktrees"/"v2")
    runtime=Runtime(_workflow(),FakeProvider([]),tmp_path/"run",workspace=RunWorkspace.at(project),
                    external_tools=build(), worktree_factory=factory)
    root = runtime._create_worker("root","integrate",None,0)
    runtime._root_id = root.id
    runtime._bind_worker_workspace(root)
    get = runtime.wf.workers["root"]
    submitted=[]
    monkeypatch.setattr(runtime,"_submit",lambda child:submitted.append(child))
    one = {**_dispatch("input"),"acceptance_cases":["read"]}
    bad = {**_dispatch("display"),"acceptance_cases":["unknown"]}
    criteria = [_case("read"),_case("show")]
    result = runtime._tool_spawn_batch(root,get,{"children":[bad,one],"acceptance_cases":criteria})
    assert "unknown" in result and len(submitted)==1
    assert root.dispatch_preflight["integration_base"] == factory.revision(project)
    assert root.dispatch_preflight["acceptance_cases"] == criteria
    assert submitted[0].dispatch_preflight["acceptance_cases"] == [criteria[0]]
    retry = {**bad,"acceptance_cases":["show"]}
    result=runtime._tool_spawn_batch(root,get,{"children":[retry,one]})
    assert len(submitted)==2 and "沿用原实例" in result
    refused=runtime._tool_spawn_batch(root,get,{"children":[dict(one,acceptance_cases=[_case("other")])]})
    assert "未覆盖" in refused and len(submitted)==2
    assert not before_integration(runtime,root)
    assert "不能从本轮排除" in before_integration(runtime,root,[{"owner":submitted[0].id}])
    (project/"product.txt").write_text("manual change")
    assert "未提交的源码修改" in before_integration(runtime,root)
    git(project,"add","--","product.txt")
    git(project,"commit","-qm","bypass")
    assert "未签收的提交" in before_integration(runtime,root)
    runtime.log.close()
