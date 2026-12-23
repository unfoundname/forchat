"""The same acceptance targets must survive implementation, suite execution and review."""
from copy import deepcopy

import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import _case, _report, _write_and_commit

from forchat.check_specs import check_scope_problem
from forchat.primitives.types import WorkerInstance
from forchat.workflows.check_binding import check_scope_matches_call
from forchat.workflows.delivery.entry_command_plan import existing_project_command
from forchat.workflows.dispatch_acceptance import prepare_cases
from forchat.worktree import initialize_snapshot_repository


def test_send_resolves_one_unambiguous_target_without_overriding_a_recipient():
    from forchat.workflows.model_tools import model_call

    args = {"to": "n002-work", "message": "Which version?"}
    operation, mapped = model_call(None, None, None, "send", args)
    assert operation == "send_worker"
    assert mapped == {"worker_id":"n002-work", "message":args["message"]}
    assert "worker_id" not in args
    with pytest.raises(ValueError, match="worker_id"):
        model_call(None, None, None, "send", {**args,"worker_id":"n003-work"})


def test_replacing_a_summary_does_not_drop_a_pending_output_offer():
    from forchat.workflows.report_input import _supplement
    worker = WorkerInstance("n002-work", "work", "Release")
    command = {"command":["python","build.py"],"outputs":["dist/release.zip"]}
    worker.report_draft = {"reason":"pending","report":{"delivery_commands":[command]}}
    rewritten = {"summary":"Updated after a failed check","verdict":"PASS"}
    assert _supplement(worker, rewritten)["delivery_commands"] == [command]
    replacement = [{"command":["python","make.py"],"outputs":["dist/other.zip"]}]
    assert _supplement(worker, {**rewritten,"delivery_commands":replacement})["delivery_commands"] == replacement
    assert not _supplement(worker, {**rewritten,"verdict":"FAIL"}).get("delivery_commands")


def test_grouped_check_and_module_output_are_replayed_on_one_merged_commit(tmp_path):
    goals = ["add", "subtract"]
    check = {"name":"arithmetic", "script":"tests/test_math.py", "covers":goals}
    inputs = ["calc/__init__.py","calc/__main__.py","tests/test_math.py"]
    scope = {"checks":[check], "candidate_files":inputs}
    main = ["python","-m","calc"]
    verify = ["python","-m","unittest","discover","-s","tests","-v"]
    commands = [{"command":main,"outputs":["out.txt"]}, {"command":verify}]
    result = _report("add")
    result[1]["case_results"].update(_report("subtract")[1]["case_results"])
    root_calls = [
        [("dispatch", {"children":[{"task":"Implement arithmetic", "acceptance_cases":goals}], "wait":True})],
        [("bash",{"command":main}), ("bash",{"command":verify})],
        [("run_checks",{"check_scope":scope,"timeout_seconds":90})],
        [("dispatch",{"children":[{"task":"Check both calculations"}],"wait":True})],
        [result],
    ]
    tests = ("import unittest\nclass TestMath(unittest.TestCase):\n"
             "    def test_add(self): self.assertEqual(3+2, 5)\n"
             "    def test_subtract(self): self.assertEqual(3-2, 1)\n"
             "if __name__ == '__main__': unittest.main()\n")
    calls = {"n001-root":root_calls, "n002-work":[
        _write_and_commit("Arithmetic", {inputs[0]:"",inputs[1]:"from pathlib import Path\nPath('out.txt').write_text('5 1')",
                                         inputs[2]:tests,".gitignore":"__pycache__/\nout.txt\n"}),
        [("run_checks",{"checks":[{"name":"tests", "script":inputs[2]}],"candidate_files":inputs})],
        [("report",{**result[1], "delivery_commands":commands})],
    ], "n003-reviewer":[[("run_checks",{})],[result]]}
    rt, root = _run(tmp_path,calls)
    try:
        assert root.report.verdict == "PASS"
        assert (rt.workspace.root/"out.txt").read_text()=="5 1"
        reviewer = rt.workers["n003-reviewer"]
        assert reviewer.check_scope == root.check_scope
        assert reviewer.check_scope["timeout_seconds"]==90
        assert reviewer.check_receipt.checks[0]["covers"] == goals
        assert reviewer.check_receipt.baseline == root.check_receipt.baseline
        assert len(rt.log.query(type="checks_result",worker_id=reviewer.id)) == 1
        changed = deepcopy(root.check_scope)
        changed["checks"][0]["covers"].pop()
        assert not check_scope_matches_call(root.check_scope, changed)
        assert set(reviewer.report.case_results) == set(root.report.case_results) == set(goals)
    finally:
        rt.log.close()


@pytest.mark.parametrize("covers", [[],["a"],["a","a"],["a","b","unknown"],"all",["a",None]])
def test_grouped_checks_cannot_drop_repeat_or_invent_targets(tmp_path, covers):
    scope = {"checks":[{"script":"suite.py","covers":covers}], "candidate_files":["suite.py"]}
    (tmp_path/"suite.py").write_text("assert True")
    if not check_scope_problem(scope):
        with pytest.raises(ValueError,match="覆盖"):
            prepare_cases({"acceptance_cases":[_case("a"),_case("b")]}, "states",
                          WorkerInstance("r","root","test"), scope, tmp_path, None, [], grouped=True)


@pytest.mark.parametrize("second,problem", [
    ({"name":"unit","script":"other.py","covers":["b"]}, "重复"),
    ({"name":"integration","script":"suite.py","covers":["b"]}, "可区分"),
    ({"name":"integration","script":"other.py","covers":["b","unknown"]}, "未声明"),
])
def test_shared_targets_still_require_distinct_evidence_and_known_names(tmp_path, second, problem):
    for file in ("suite.py","other.py"):
        (tmp_path/file).write_text("assert True")
    scope = {"checks":[{"name":"unit","script":"suite.py","covers":["a","b"]}, second],
             "candidate_files":["suite.py"]}
    with pytest.raises(ValueError, match=problem):
        prepare_cases({"acceptance_cases":[_case("a"),_case("b")]}, "states",
                      WorkerInstance("r","root","test"), scope, tmp_path, None, [], grouped=True)


def test_delivery_modules_require_a_committed_project_entry(tmp_path):
    (tmp_path/"pkg").mkdir()
    (tmp_path/"pkg"/"__main__.py").write_text("print('ok')")
    initialize_snapshot_repository(tmp_path)
    (tmp_path/"untracked.py").write_text("pass")
    def allowed(*argv):
        return existing_project_command(tmp_path, ("python","-m",*argv), allow_script_args=True)
    assert allowed("pkg", "verify")
    assert not existing_project_command(tmp_path, ("python","-m","pkg"))
    for args in [("untracked",),("pip","install","anything"),("http.server",),("..pkg",),
                 ("unittest","discover","-s","../outside"),("unittest","discover","-s","tests")]:
        assert not allowed(*args)


def test_builtin_validation_grades_review_and_real_integrated_worktrees(tmp_path):
    from pathlib import Path

    from test_requirement_driven import FLOW, WORKFLOWS, _responder

    from forchat.primitives import EventLog
    from forchat.providers import FakeProvider
    from forchat.tool_bridge import build, build_skill_loader
    from forchat.workflow_validation import validate_workflow

    package = WORKFLOWS/FLOW
    definitions = {"total":"sum(values)", "labels":"list(dict.fromkeys(values))"}
    commands = {key:{"script":"verify.py","name":key,"args":[key]} for key in definitions}
    scope = {"checks":list(commands.values()),"candidate_files":["total.py","labels.py"]}
    outcome = _report("total")
    outcome[1]["case_results"].update(_report("labels")[1]["case_results"])
    scripts = {
        "n001-reviewer":[[("run_checks",{"checks":[commands["total"]],"candidate_files":["total.py"]})],
                         [("report",{"verdict":"FAIL","summary":"Wrong total: got row count."})]],
        "n001-root":[[("dispatch",{"children":[{"task":key,"acceptance_cases":[key]} for key in definitions]})],
                     [("wait",{})], [("run_checks",{"check_scope":scope})],
                     [("dispatch",{"children":[{"template":"reviewer","task":"Verify"}],"wait":True})],[outcome]],
        "n004-reviewer":[[("run_checks",{})],[outcome]],
    }
    for i,(key,expression) in enumerate(definitions.items(),2):
        scripts[f"n{i:03d}-work"]=[
            _write_and_commit(key,{f"{key}.py":f"def {key}(values):\n    return {expression}\n"}),
            [("run_checks",{"checks":[commands[key]],"candidate_files":[f"{key}.py"]})],
            [_report(key)]]
    result = validate_workflow(package,package/"validation.plan.json",output=tmp_path,
                               provider=FakeProvider(_responder(scripts)),model="fake",
                               external_tools=build(),skill_loader=build_skill_loader())
    assert result["status"]=="passed", (result["status"],result.get("blocked_at"))
    attempt=result["integration"]["attempts"][0]
    events=list(EventLog.iter_existing(Path(attempt["run_dir"])))
    assert len([r for r in events if r["type"]=="slice_merged"])==2
    assert not any(scripts.values())
    assert not (package/"cases/readings/seed/.git").exists()
    files = {f["path"] for f in attempt["files"] if f["area"]=="workspace"}
    assert {"total.py","labels.py"} <= files
    assert not any(".worktrees" in name for name in files)


def test_wait_and_review_receive_implementation_gaps_with_the_original_promise(tmp_path):
    from test_requirement_driven import _scope
    check = ("run_checks",{"check_scope":_scope("export","result.txt")})
    result = _report("export")
    note = "Actual export is currently a stub. Only the isolated example is covered."
    stop = ("report", {"verdict":"FAIL","summary":"Missing real export."})
    prompts = []
    runtime,root = _run(tmp_path,{
        "n001-root":[[("dispatch",{"children":[{"task":"Export","acceptance_cases":["export"]}]})],
                     [("wait",{})],[check],
                     [("dispatch",{"children":[{"template":"reviewer","task":"Check scope."}],"wait":True})],[stop]],
        "n002-work":[_write_and_commit("example", {"result.txt":"stub","test_export.py":"assert True"}),
                     [check],[("report",{**result[1],"unresolved":[note]})]],
        "n003-reviewer":[[stop]]},before_turn=prompts.append)
    try:
        reviewer = next(p for p in prompts if "你的 worker id 是 n003-reviewer" in p)
        assert root.task in reviewer and note in reviewer and "n002-work" in reviewer
        signer = runtime.workers["n003-reviewer"]
        prompt = runtime._initial_messages(signer, runtime.wf.workers[signer.template])
        assert signer.task in prompt[0]["content"]
        assert prompt[-1] == {"role":"user","content":root.task}
        assert "功能" in reviewer and "正文" in reviewer
        wait = next(e for e in runtime.log.iter_events("tools") if e["type"]=="tool_result" and e["tool"]=="wait")
        assert note in wait["result"]
        assert "run_checks" in wait["result"] and "独验" in wait["result"]
        assert root.report.verdict=="FAIL"
    finally:
        runtime.log.close()
