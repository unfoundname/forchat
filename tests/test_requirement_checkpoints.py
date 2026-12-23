"""A transfer of committed inputs is not an acceptance or a merge."""
import shutil
from threading import Event

import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import _write_and_commit

STOP = ("report", {"summary": "End probe", "verdict":"FAIL"})
pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")


def exercise_checkpoint_wakeup(tmp_path):
    if not shutil.which("git"):
        return
    release = Event()
    scripts = {
        "n001-root": [
            [("dispatch", {"shared":"Input: [3,4]. Output: 7.",
                           "acceptance_cases":["input","view","final"],
                           "children":[{"task":"input","acceptance_cases":["input"]},
                                       {"task":"view","acceptance_cases":["view"]}]})],
            [("wait", {"worker_ids":["n002-work"],"until":"any","timeout_seconds":6})],
            [("wait", {"worker_ids":["n002-work"],"until":"any","timeout_seconds":0.15})],
            [STOP],
        ],
        "n002-work": [_write_and_commit("source",{"shared.py":"data = [3,4]\n"}),[STOP]],
        "n003-work": [[STOP]],
    }
    def hold(system):
        if "你的 worker id 是 n002-work" in system and len(scripts["n002-work"])==1:
            release.wait(15)
        if "你的 worker id 是 n001-root" in system and len(scripts["n001-root"])==1:
            release.set()
    rt,root = _run(tmp_path, scripts, before_turn=hold)
    try:
        waits = [e["result"] for e in rt.log.iter_events("tools") if e["type"]=="tool_result"
                 and e["worker_id"]==root.id and e['tool']=="wait"]
        assert "shared.py" in waits[0] and "from_commit" in waits[0], waits
        assert "from_commit" not in waits[1]
        checkpoint, = rt.log.query(type="slice_checkpoint",worker_id=root.id)
        assert checkpoint["head"] in waits[0] and checkpoint["owner"]=="n002-work"
        assert checkpoint["ts"] < rt.log.query(type="worker_done", worker_id="n002-work")[0]["ts"]
        assert not rt.log.query(type="slice_merged")
        assert not (rt.workspace.root/"shared.py").exists()
    finally:
        release.set()
        rt.log.close()


def test_consumer_uses_only_the_announced_commit_before_its_owner_finishes(tmp_path):
    import re

    from test_requirement_driven import _report, _responder, _scope
    from test_requirement_plan import _specs, _workflow

    from forchat.primitives import Runtime, RunWorkspace
    from forchat.providers import FakeProvider
    from forchat.tool_bridge import build
    from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

    project = tmp_path/"project"
    project.mkdir()
    initialize_snapshot_repository(project, empty=True)
    ready = Event()
    root, source, view, consumer = "n001-root","n002-work","n003-work","n004-work"
    final = {"checks":[{"name":k,"script":"test_"+k+".py"} for k in ("input","view","total")],
             "candidate_files":["shared.py","view.py","final.txt","total.py"]}
    done = ("report", {"summary":"Done","verdict":"PASS","case_results":{
        k:_report(k)[1]["case_results"][k] for k in ("input","view","total")}})
    def dispatch(task):
        return {"task":task,"acceptance_cases":[task]}
    req = {"children":[dispatch("total")],"from_commit":"0"*40}
    scripts={
        root:[
            [("dispatch",{"shared":"data = [3, 4]. Use a local list until the shared file exists.",
                          "children":[dispatch("input"),dispatch("view")],
                          "acceptance_cases":["input","view","total"]})],
            [("wait",{"worker_ids":[source],"until":"any","timeout_seconds":12})],
            [("dispatch",dict(req))],
            [("dispatch",req)],
            [("wait",{"worker_ids":[consumer],"timeout_seconds":25})],
            [("wait",{"worker_ids":[source,consumer],"until":"any","timeout_seconds":0.25})],
            [("wait",{"worker_ids":[consumer,source,view],"until":"all","timeout_seconds":40})],
            [("run_checks",{"check_scope":final})],
            [("dispatch",{"children":[{"template":"reviewer","task":"Verify"}],"wait":True})],
            [done]],
        source:[
            _write_and_commit("initial",{"shared.py":"data = [3,4]\n"}),
            [("write",{"path":"scratch.txt","content":"never committed"})],
            _write_and_commit("finish",{"final.txt":"done","test_input.py":"assert 3+4==7"}),
            [("run_checks",_scope("input","shared.py","final.txt"))],[_report("input")]],
        view:[
            _write_and_commit("view",{"view.py":"def render(x): return str(x)",
                                     "test_view.py":"from view import render\nassert render(7)=='7'"}),
            [("run_checks",_scope("view","view.py"))],[_report("view")]],
        consumer:[
            _write_and_commit("total",{"total.py":"from shared import data\nvalue=sum(data)",
                                      "test_total.py":"from total import value\nassert value==7"}),
            [("run_checks",_scope("total","total.py"))],[_report("total")]],
        "n005-reviewer":[[("run_checks",{})],[done]],
    }
    answer=_responder(scripts)
    observations={}
    def respond(messages):
        worker=re.search(r"你的 worker id 是 (n\d+-\w+)",messages[0]["content"])[1]
        left=len(scripts[worker])
        if worker==source and left==3:
            ready.wait(45)
        if worker==root and left==8:
            found=re.search(r'from_commit="([0-9a-f]{40,64})"',messages[-1]["content"])
            observations["notice"]=messages[-1]["content"]
            if found:
                req["from_commit"]=found[1]
            observations["schema"]=_specs(rt,rt.workers[root])["dispatch"]["properties"]
        if worker==root and left==7:
            observations["bad"]=messages[-1]["content"]
        if worker==root and left==5:
            observations["early"]=messages[-1]["content"]
            observations["clean"]=not (project/"shared.py").exists()
        if worker==root and left==4:
            observations["next"]=messages[-1]["content"]
            ready.set()
        return answer(messages)
    rt=Runtime(_workflow(),FakeProvider(respond),tmp_path/"events",workspace=RunWorkspace.at(project),
               external_tools=build(),worktree_factory=GitWorktreeFactory(project,project/".worktrees"/"test"))
    try:
        result=rt.start("Verify early handoff")
        assert "from_commit" in observations["schema"], observations
        assert "错误" in observations["bad"] and "暂缓" in observations["early"]
        assert "本次等待时长已到" in observations["next"], observations["next"]
        assert observations["clean"] and result.report.verdict=="PASS",result.report
        created=rt.workers[consumer].dispatch_preflight
        assert created["slice_base"]==req["from_commit"] and created["base_owner"]==source
        tree=project/created["slice_checkout"]
        assert (tree/"shared.py").is_file() and not (tree/"scratch.txt").exists()
        assert not (tree/"final.txt").exists() and (project/"final.txt").is_file()
        assert (project/"total.py").is_file() and not (project/"scratch.txt").exists()
        assert rt.log.query(type="report",worker_id=consumer)[0]["ts"] < rt.log.query(
            type="report",worker_id=source)[0]["ts"]
        assert len(rt.workers)==5
    finally:
        ready.set()
        rt.log.close()


def test_nested_owner_can_forward_an_intermediate_commit_with_both_contracts(tmp_path):
    import re

    from test_requirement_driven import _report, _responder, _scope
    from test_requirement_plan import _specs, _workflow

    from forchat.primitives import Runtime, RunWorkspace
    from forchat.providers import FakeProvider
    from forchat.tool_bridge import build
    from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

    project = tmp_path / "project"
    project.mkdir()
    initialize_snapshot_repository(project, empty=True)
    release = Event()
    root, owner, upstream, downstream = "n001-root", "n002-work", "n003-work", "n004-work"
    requirement = {"task": "total", "acceptance_cases": ["total"]}
    first = "Data format " + ("example " * 160) + "upper-bound-example"
    local = "Local transfer " + ("sample " * 160) + "local-bound-example"
    follow = {"children": [requirement], "from_commit": "0" * 40}
    final = ("run_checks", {"check_scope": _scope("total", "shared.py", "total.py", "ready.txt")})
    scripts = {
        root: [[("dispatch", {"children": [requirement], "wait": True, "shared": first})], [final],
               [("dispatch", {"children": [{"template": "reviewer", "task": "review"}], "wait": True})],
               [_report("total")]],
        owner: [[("dispatch", {"children": [{"task": "input", "acceptance_cases": ["input"]}], "shared": local})],
                [("wait", {"until": "commit", "worker_ids": [upstream], "timeout_seconds": 10})],
                [("dispatch", follow)], [("wait", {"worker_ids": [downstream], "merge": False, "until": "all"})],
                [("wait", {"worker_ids": [upstream, downstream], "until": "all"})], [final], [_report("total")]],
        upstream: [_write_and_commit("input", {"shared.py": "data = [3, 4]\n"}),
                   _write_and_commit("finish", {"ready.txt": "ready", "test_input.py": "assert True"}),
                   [("run_checks", _scope("input", "shared.py", "ready.txt"))], [_report("input")]],
        downstream: [_write_and_commit("total", {"total.py": "from shared import data\nvalue = sum(data)",
                         "test_total.py": "from total import value\nassert value == 7"}),
                     [("run_checks", _scope("total", "total.py"))], [_report("total")]],
        "n005-reviewer": [[("run_checks", {})], [_report("total")]],
    }
    answer = _responder(scripts)
    seen = {}

    def respond(messages):
        system = messages[0]["content"]
        who = re.search(r"你的 worker id 是 (n\d+-\w+)", system)[1]
        if who == upstream and len(scripts[who]) == 3:
            release.wait(35)
        if who == owner and len(scripts[who]) == 5:
            seen["ops"] = _specs(runtime, runtime.workers[who])
            match = re.search(r'from_commit="([0-9a-f]{40,64})"', messages[-1]["content"])
            if not match:
                release.set()
            else:
                follow["from_commit"] = match[1]
        if who == owner and len(scripts[who]) == 3:
            release.set()
        if who == downstream:
            seen.setdefault("consumer", system)
        return answer(messages)

    runtime = Runtime(_workflow(), FakeProvider(respond), tmp_path / "run", workspace=RunWorkspace.at(project),
                      external_tools=build(), worktree_factory=GitWorktreeFactory(project, project / ".worktrees" / "r"))
    try:
        result = runtime.start("Compute the total.")
        assert "commit" in seen["ops"]["wait"]["properties"]["until"]["enum"]
        assert "from_commit" in seen["ops"]["dispatch"]["properties"]
        assert all(marker in seen["consumer"] for marker in ("upper-bound-example", "local-bound-example"))
        assert result.report.verdict == "PASS", result.report
        assert runtime.log.query(type="report", worker_id=downstream)[0]["ts"] < runtime.log.query(
            type="report", worker_id=upstream)[0]["ts"]
        binding = runtime.workers[downstream].dispatch_preflight
        assert binding["base_owner"] == upstream and binding["slice_base"] == follow["from_commit"]
        assert not (project / binding["slice_checkout"] / "ready.txt").exists()
        assert (project / "ready.txt").is_file() and (project / "total.py").is_file()
    finally:
        release.set()
        runtime.log.close()


def test_sync_only_merge_does_not_wake_parent_but_a_followup_change_does(tmp_path):
    from test_requirement_driven import _report, _scope
    source = "n002-work"
    synced, allow_change, finish = Event(), Event(), Event()
    scripts = {"n001-root": [
        [("dispatch", {"children":[{"task": k, "acceptance_cases":[k]} for k in ("first", "second")],
                       "shared":"two independent inputs", "wait":True})],
        [("send", {"worker_id":source, "after_delivery":1, "message":"Update the input."})],
        [("wait", {"worker_ids":[source], "until":"commit", "timeout_seconds":0.65})],
        [("wait", {"worker_ids":[source], "until":"commit", "timeout_seconds":10})],
        [STOP],
    ]}
    for worker, key in ((source,"first"), ("n003-work","second")):
        scripts[worker] = [
            _write_and_commit(key, {key+".txt":key, f"test_{key}.py":"assert 1\n"}),
            [("run_checks",_scope(key,key+".txt"))], [_report(key)]]
    scripts[source].extend([
        [("bash", {"command":["git","merge","--no-ff","-m","sync","integration"]})],
        _write_and_commit("next", {"new.txt":"new"}),[STOP]])
    def hold(system):
        if f"你的 worker id 是 {source}" in system:
            if len(scripts[source])==2:
                synced.set()
                allow_change.wait(15)
            elif len(scripts[source])==1:
                finish.wait(18)
        if "你的 worker id 是 n001-root" in system:
            left = len(scripts["n001-root"])
            if left==3:
                synced.wait(10)
            if left==2:
                allow_change.set()
            if left==1:
                finish.set()
    rt,root = _run(tmp_path,scripts,before_turn=hold)
    try:
        assert synced.is_set()
        rows = rt.log.query(type="slice_checkpoint",worker_id=root.id)
        assert [e["paths"] for e in rows]==[["new.txt"]]
    finally:
        finish.set()
        allow_change.set()
        rt.log.close()


@pytest.mark.parametrize("length", [7, 40])
def test_owner_can_name_its_own_current_commit_without_waiting_for_itself(tmp_path, length):
    from forchat.workflows.dispatch_commits import checkpoint_for_batch
    from forchat.worktree import GitWorktreeFactory

    req = {"task": "read prepared input", "acceptance_cases": ["total"]}
    follow = {"children": [req], "shared": "Use input.txt as the sample input.", "wait": True}
    scripts = {
        "n001-root": [[("dispatch", {"children": [req], "shared": "Input is a decimal.", "wait": True})], [STOP]],
        "n002-work": [_write_and_commit("input", {"input.txt": "42"}),
                      [("dispatch", follow)], [STOP]],
        "n003-work": [[STOP]],
    }

    def load_head(system):
        if "你的 worker id 是 n002-work" in system and len(scripts["n002-work"]) == 2:
            file, = (tmp_path / "project" / ".worktrees" / "test").glob("*/input.txt")
            follow["from_commit"] = GitWorktreeFactory.revision(file.parent)[:length]

    rt, _ = _run(tmp_path, scripts, before_turn=load_head)
    try:
        parent = rt.workers["n002-work"]
        binding = rt.workers["n003-work"].dispatch_preflight
        assert binding["slice_base"].startswith(follow["from_commit"])
        assert binding["slice_base"] == GitWorktreeFactory.revision(rt.workspace.root / parent.scope[0])
        assert (rt.workspace.root / binding["slice_checkout"] / "input.txt").read_text("utf8") == "42"
        assert not binding.get("base_owner") and not rt.log.query(type="slice_merged")
        stale = {"from_commit": parent.dispatch_preflight["slice_base"]}
        assert stale["from_commit"] != follow["from_commit"]
        with pytest.raises(ValueError, match="wait"):
            checkpoint_for_batch(rt, parent, rt.wf.workers["work"], [{"template": "work"}], stale)
    finally:
        rt.log.close()
