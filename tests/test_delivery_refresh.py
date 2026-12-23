"""A current, exact build in the integration checks supersedes its old hash."""
import hashlib
import shutil

import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import _case, _dispatch, _report, _scope, _write_and_commit
from test_requirement_plan import _specs

from forchat.workflows.delivery.delivery_commands import delivery_plan, pending_delivery_problem

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="Git worktrees required")


def test_missing_tracked_paths_identify_the_specific_check_not_all_sources(tmp_path):
    from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository
    (tmp_path/"source.txt").write_text("tracked")
    initialize_snapshot_repository(tmp_path)
    factory = GitWorktreeFactory(tmp_path, tmp_path/".worktrees")
    with pytest.raises(ValueError) as err:
        factory.delivery_revision(tmp_path, ["source.txt","tests/本地检查.mjs"])
    assert "tests/本地检查.mjs" in str(err.value) and "source.txt" not in str(err.value)


def test_reverify_existing_checkout_accepts_exact_commands_at_original_head_without_a_merge(tmp_path):
    prompts = []
    cmd = ["python", "verify.py"]
    check = ("run_checks", {"check_scope": _scope("package", "data.txt")})
    report = _report("package")
    rt, root = _run(tmp_path, {
        "n001-root":[[("dispatch",{"children":[_dispatch("package")], "wait":True})],
                     [("bash", {"command":cmd})], [check],
                     [("dispatch", {"children":[{"template":"reviewer","task":"Verify data."}],"wait":True})],
                     [report]],
        "n002-work":[[("write",{"path":".evidence/check.py","content":"from pathlib import Path\nassert Path('data.txt').is_file()"})],
                     [("run_checks",{"checks":[{"script":".evidence/check.py","name":"package"}],
                                     "candidate_files":["data.txt",".evidence/check.py"]})],
                     [("report",{**report[1],"delivery_commands":[cmd]})]],
        "n003-reviewer":[[("run_checks",{})], [report]],
    }, before_turn=prompts.append, seed={"data.txt":"ok",".gitignore":".evidence/\n",
             "test_package.py":"from pathlib import Path\nassert Path('data.txt').read_text()=='ok'",
             "verify.py":"from pathlib import Path\nprint(Path('data.txt').read_text())"})
    try:
        assert root.report.verdict == "PASS"
        assert root.dispatch_preflight["integration_base"] in prompts[0]
        assert not rt.log.query(type="slice_merged")
        assert not rt.log.query(type="tool_rejected")
        assert delivery_plan(rt,root).commit == root.dispatch_preflight["integration_base"]
        assert any(e.get("delivery_command",{}).get("argv")==cmd for e in rt.log.query(type="tool_result"))
        from forchat.primitives.types import WorkerInstance
        from forchat.workflows.model_tools import wait_args
        rt.workers["next"] = WorkerInstance("next","work","Next",parent_id=root.id,status="running")
        args = wait_args(rt, root, rt.wf.workers[root.template], {"until":"any"})
        assert args.get("worker_ids") == ["next"]
    finally:
        rt.log.close()


@pytest.mark.parametrize("matches",[True,False,None])
def test_ignored_build_never_needs_a_commit_unless_it_conflicts_with_a_present_copy(tmp_path,matches):
    check = ("run_checks",{"checks":[{"name":"package","script":"test_package.py"}],
                            "candidate_files":["data.txt","dist/result.json"]})
    report = _report("package")
    stop = ("report",{"verdict":"FAIL","summary":"Stop"})
    def init(_):
        target=tmp_path/"project/dist/result.json"
        if matches is not None and not target.exists():
            target.parent.mkdir(exist_ok=True)
            target.write_text("same")
    rt, root = _run(tmp_path,{
        "n001-root":[[("dispatch",{"children":[_dispatch("package")],"wait":True})],[stop]],
        "n002-work":[[("write",{"path":"dist/result.json","content":"same" if matches else "wrong"})],
                     [check],[report],*([] if matches is not False else [[stop]])],
    },before_turn=init,seed={"data.txt":"ok",".gitignore":"dist/\n",
           "test_package.py":"from pathlib import Path\nassert Path('dist/result.json').is_file()"})
    try:
        assert rt.workers["n002-work"].report.verdict == ("PASS" if matches is not False else "FAIL")
        assert not rt.log.query(type="slice_merged")
        if matches is None:
            assert not (rt.workspace.root/"dist/result.json").exists()
        else:
            assert (rt.workspace.root/"dist/result.json").read_text()=="same"
        if matches is False:
            assert "dist/result.json" in rt.log.query(type="report_pending")[0]["missing"]
    finally:
        rt.log.close()


def test_force_added_private_probe_cannot_change_the_reviewed_head(tmp_path):
    probe=".evidence/local-probe.py"
    check = ("run_checks",{"checks":[{"name":"package","script":probe}],"candidate_files":[probe,"data.txt"]})
    stop = ("report",{"verdict":"FAIL","summary":"Stop"})
    rt, root = _run(tmp_path,{
        "n001-root":[[("dispatch",{"children":[_dispatch("package")],"wait":True})],[stop]],
        "n002-work":[[("write",{"path":probe,"content":"from pathlib import Path\nassert Path('data.txt').exists()"}),
                      ("bash",{"command":["git","add","-f","--",probe]}),
                      ("bash",{"command":["git","commit","-m","private probe"]})],
                     [check],[_report("package")]],
    }, seed={"data.txt":"ok",".gitignore":".evidence/\n"})
    try:
        from forchat.worktree import GitWorktreeFactory
        assert not rt.log.query(type="slice_merged")
        assert GitWorktreeFactory.revision(rt.workspace.root) == root.dispatch_preflight["integration_base"]
        assert not (rt.workspace.root/probe).exists()
        assert any("临时" in e["result"] for e in rt.log.query(type="tool_result") if e["tool"] in ("dispatch","report"))
    finally:
        rt.log.close()


@pytest.mark.parametrize("path,accepted", [
    (".screenshots/local-probe.py", True), (".evidence/local-probe.py", True), ("src/not-delivered.py", False)])
def test_unchanged_verification_can_use_a_private_probe_without_committing_evidence(tmp_path,path,accepted):
    check = ("run_checks", {"check_scope":{"checks":[{"name":"package","script":path}],
                                            "candidate_files":[path,"data.txt"]}})
    report = _report("package")
    stop = ("report",{"verdict":"FAIL", "summary":"Stop here."})
    rt, root = _run(tmp_path, {
        "n001-root":[[("dispatch",{"children":[_dispatch("package")],"wait":True})], [stop]],
        "n002-work":[[("write",{"path":path,"content":"from pathlib import Path\nassert Path('data.txt').read_text()=='ok'"})],
                     [check],[report],*([] if accepted else [[stop]])],
    },seed={"data.txt":"ok",".gitignore":".screenshots/\n.evidence/\n"})
    try:
        worker = rt.workers["n002-work"]
        assert worker.report.verdict == ("PASS" if accepted else "FAIL")
        hint = _specs(rt,worker)["report"]["properties"]["artifacts"]["description"]
        assert ".evidence/" in hint and "不提交" in hint
        assert not rt.log.query(type="slice_merged")
        assert not (rt.workspace.root/path).exists()
        if accepted:
            from forchat.primitives.check_receipt import published_check_receipt_view
            assert published_check_receipt_view(worker)
            (rt.workspace.root/worker.dispatch_preflight["slice_checkout"]/path).write_text("changed")
            assert published_check_receipt_view(worker) is None
        else:
            assert any(path in x["missing"] for x in rt.log.query(type="report_pending"))
    finally:
        rt.log.close()


@pytest.mark.parametrize("variant", ["normal","repeated-command","copied","changed-file","other-args","different-copy"])
def test_unchanged_project_can_replay_only_a_current_child_probe_in_both_review_sessions(tmp_path,variant):
    tamper = variant in {"changed-file", "other-args", "different-copy"}
    probe=".evidence/check.py"
    check = {"name":"package","script":probe}
    local = ("run_checks",{"checks":[check],"candidate_files":["data.txt",probe]})
    scope = {"checks":[dict(check)], "candidate_files":["data.txt"]}
    report = _report("package")
    stop = ("report",{"verdict":"FAIL","summary":"Do not approve changed evidence"})
    def bind(_):
        tree = tmp_path/"project"
        scripts = list((tree/".worktrees/test").glob("*/"+probe))
        if scripts and "你的 worker id 是 n001-root" in _ and scope["checks"][0]["script"] == probe:
            canonical = scripts[0].relative_to(tree).as_posix()
            if variant in ("copied", "different-copy"):
                (tree/probe).parent.mkdir(exist_ok=True)
                shutil.copyfile(scripts[0], tree/probe)
                if variant == "different-copy":
                    (tree/probe).write_text("raise AssertionError('other file')")
            else:
                scope["checks"][0]["script"] = canonical
            if variant in ("repeated-command", "copied", "different-copy","other-args"):
                name = scope["checks"][0]["script"]
                scope["checks"][0]["args"] = ["python",name] + (["--different"] if variant=="other-args" else [])
                scope["candidate_files"].append(name)
        if variant == "changed-file" and scripts and "你的 worker id 是 n001-root" in _:
            scripts[0].write_text("raise AssertionError('changed after handoff')")
    scripts = {
        "n001-root":[[("dispatch",{"children":[_dispatch("package")],"wait":True})],
                     [("run_checks",{"check_scope":scope})],
                     *([[stop]] if tamper else [[("dispatch",{"children":[
                         {"template":"reviewer","task":"Independently verify."}], "wait":True})],[report]])],
        "n002-work":[[("write",{"path":probe,"content":
                       "from pathlib import Path\nassert Path('data.txt').read_text()=='ok'"})],
                     [local],[("report",{**report[1],"artifacts":[probe]})]],
    }
    if not tamper:
        scripts["n003-reviewer"]=[[("run_checks",{})],[report]]
    rt,root = _run(tmp_path,scripts,before_turn=bind,seed={"data.txt":"ok",".gitignore":".evidence/\n"})
    try:
        assert rt.workers["n002-work"].report.verdict == "PASS"
        assert not rt.log.query(type="slice_merged")
        if tamper:
            assert not rt.log.query(type="checks_result",worker_id=root.id)
            assert not root.check_scope and root.report.verdict == "FAIL"
        else:
            assert root.report.verdict == "PASS"
            reviewer = rt.workers["n003-reviewer"]
            assert reviewer.report.verdict == "PASS"
            assert (rt.workspace.root/probe).exists() == (variant == "copied")
            assert reviewer.report.check_receipt == root.report.check_receipt
            assert set(root.report.check_receipt["candidate_files"])=={"data.txt"}
            assert len(rt.log.query(type="checks_result"))==3
            frozen = root.check_scope["checks"][0]
            assert frozen["script"].startswith(".worktrees/") and not frozen.get("args")
            (rt.workspace.root/frozen["script"]).write_text("pass")
            assert not reviewer.check_receipt.current() and not root.check_receipt.current()
    finally:
        rt.log.close()


def test_dispatch_understands_an_exact_merged_head_and_a_review_note_without_replacing_cases(tmp_path):
    from forchat.worktree import GitWorktreeFactory
    goal = {"expected":"package","setup":"Open the supplied file"}
    task = {"task":"Verify data.","acceptance_cases":[goal]}
    review = {"children":[{"task":"Check the candidate."}],"wait":True,"shared":"Only use loopback."}
    check = ("run_checks", {"check_scope": _scope("package", "data.txt")})
    report = _report("package")
    def pin(_):
        review["from_commit"] = GitWorktreeFactory.revision(tmp_path/"project")
    rt, root = _run(tmp_path, {
        "n001-root":[[("dispatch",{"children":[task],"wait":True})],[check],[("dispatch",review)],[report]],
        "n002-work":[_write_and_commit("input",{"data.txt":"ok","test_package.py":"assert True"}),
                     [check],[report]],
        "n003-reviewer":[[("run_checks",{})],[report]],
    }, before_turn=pin)
    try:
        assert root.report.verdict == "PASS"
        reviewer = rt.workers["n003-reviewer"]
        assert "Only use loopback." in reviewer.task
        assert reviewer.dispatch_preflight["acceptance_cases"] == [{**goal,"name":"package"}]
        assert not rt.log.query(type="spawn_rejected")
        assert not rt.state.get("contracts")
    finally:
        rt.log.close()


def test_exact_check_at_same_commit_uses_its_last_digest_and_invalidation_removes_it():
    from types import SimpleNamespace

    from forchat.workflows.delivery.delivery_commands import _history
    worker = SimpleNamespace(id="root", delivery=1, dispatch_preflight={"integration_base":"start"})
    command = ("python","build.py")
    rows = [
        {"type":"slice_merged", "owner":"builder", "previous":"start", "head":"next", "target":"next"},
        {"type":"tool_result", "passed":True,
         "delivery_command":{"commit":"next","argv":command,"outputs":{"index.html":"old"}}},
        {"type":"checks_result","passed":True,"receipt":{
            "checks":[{"script":"build.py", "cwd":"."}], "candidate_files":{"index.html":"new"}}}]
    runtime = SimpleNamespace(log=SimpleNamespace(iter_events=lambda: (
        {**row,"worker_id":"root","delivery":1} for row in rows)))
    proof = _history(runtime,worker,())[-1][command]
    assert proof.get("candidates",{}).get("index.html") == "new"
    rows.append({"type":"checks_invalidated"})
    assert not _history(runtime,worker,())[-1].get(command,{}).get("candidates")


def test_new_scoped_build_after_repair_reaches_independent_review(tmp_path):
    build = {"command": ["python", "build.py"], "outputs": ["dist/index.html"]}
    package = {"command": ["python", "bundle.py"], "outputs": ["dist/app.zip"]}
    report = _report("page")
    handoff = ("report", {**report[1], "delivery_commands": [build, package]})
    probe = ("run_checks", {"check_scope": _scope("page", "page.txt")})
    check = ("run_checks", {"check_scope": {
        "checks": [{"name": "page", "script": "build.py"}], "candidate_files": ["page.txt"]}})
    repair = ("send", {"worker_id": "n002-work", "message": "Fix the page and verify it again."})
    review = ("dispatch", {"children": [{"template":"reviewer", "task":"Read the current package"}], "wait":True})
    run_pack = ("bash", {"command": package["command"]})
    scripts = {
        "n001-root": [
            [("dispatch", {"children":[_dispatch("page")], "wait":True})],
            [("bash", {"command":build["command"]})], [run_pack], [check],
            [repair], [("wait", {})],
            [run_pack], [("run_checks", {})], [review], [report]],
        "n002-work": [
            _write_and_commit("page", {
                "page.txt":"first", ".gitignore":"dist/\n",
                "test_page.py":"from pathlib import Path\nassert Path('page.txt').read_text()",
                "build.py":("from pathlib import Path\nPath('dist').mkdir(exist_ok=True)\n"
                            "Path('dist/index.html').write_bytes(Path('page.txt').read_bytes())"),
                "bundle.py":("from pathlib import Path\nimport runpy\nrunpy.run_path('build.py')\n"
                             "Path('dist/app.zip').write_bytes(Path('dist/index.html').read_bytes())")}),
            [probe], [handoff], _write_and_commit("repair", {"page.txt":"final"}),
            [("run_checks", {})], [handoff]],
        "n003-reviewer": [[("run_checks", {})], [report]],
    }
    rt, parent = _run(tmp_path, scripts)
    try:
        assert parent.report.verdict == "PASS"
        digest = hashlib.sha256(b"final").hexdigest()
        for worker in (parent, rt.workers["n003-reviewer"]):
            assert worker.report.check_receipt["candidate_files"]["dist/index.html"] == digest
        assert not pending_delivery_problem(rt, parent)
        (rt.workspace.root/"dist/index.html").write_text("tampered")
        problem = pending_delivery_problem(rt, parent)
        assert "dist/index.html" in problem and "build.py" in problem
    finally:
        rt.log.close()


def test_one_identical_entry_with_explicit_coverage_keeps_both_goals_for_review(tmp_path):
    result = _report("lookup")
    result[1]["case_results"].update(_report("export")[1]["case_results"])
    check = ("run_checks",{"check_scope":{"checks":[
        {"name":"first","script":"test_lookup.py","covers":["lookup"]},
        {"name":"second","script":"test_lookup.py","covers":["export"]}],
        "candidate_files":["data.txt"]}})
    child = {"task":"Deliver both views", "acceptance_cases":["lookup","export"]}
    local = ("run_checks",{"check_scope":_scope("lookup","data.txt")})
    submit = ("report",{**result[1],"case_results":{k:{**v,"required_image":""}
                                                    for k,v in result[1]["case_results"].items()}})
    rt, root = _run(tmp_path,{
        "n001-root":[[("dispatch",{"children":[child],"wait":True})],[check],
                     [("dispatch",{"children":[{"template":"reviewer","task":"Review both."}],"wait":True})],[result]],
        "n002-work":[_write_and_commit("both",{"data.txt":"7","test_lookup.py":
            "from pathlib import Path\nassert '7' in Path('data.txt').read_text()"}),[local],[submit]],
        "n003-reviewer":[[("run_checks",{})],[result]],
    })
    try:
        assert root.report.verdict == "PASS" and not rt.log.query(type="report_pending")
        for worker in (root,rt.workers["n003-reviewer"]):
            entry, = worker.report.check_receipt["checks"]
            assert entry["covers"] == ["lookup","export"] and len(worker.report.case_results)==2
    finally:
        rt.log.close()


def _verify_branch(tmp_path, retry, *, changed=False, approve=False, repeat=None):
    original = _dispatch("lookup")
    check = ("run_checks", {"check_scope": _scope("lookup", "data.txt")})
    result = _report("lookup")
    partial = ("report", {"verdict":"FAIL", "summary":"Evidence missing.", "artifacts":["data.txt"]})
    finish = ("report", {"verdict":"FAIL", "summary":"Blocked"})
    def launch(item):
        return ("dispatch", {"children":[item], "wait":True})
    scripts = {
        "n001-root": [
            [launch(original)],
            *([[check], [launch({"template":"reviewer", "task":"Verify integrated behavior."})], [result]]
              if approve else [[finish]])],
        "n002-work": [
            _write_and_commit("initial", {"data.txt":"ready", "test_lookup.py":
                "from pathlib import Path\nassert Path('data.txt').read_text() in ('ready','changed')"}),
            [launch(original)], [launch(retry)],
            *([_write_and_commit("change", {"data.txt":"changed"})] if changed else []),
            *([[launch(repeat)]] if repeat else []),
            [check], [result], *([] if approve or repeat else [[finish]])],
        "n003-work": [[partial]],
        "n004-work": [[check], [result]],
    }
    if approve:
        scripts["n005-reviewer"] = [[("run_checks", {})], [result]]
    if repeat and changed:
        scripts["n005-work"] = [[check], [result]]
    return _run(tmp_path, scripts)


@pytest.mark.parametrize("changed", [False, True])
def test_same_partial_and_revision_share_a_verifier_even_when_task_changes(tmp_path, changed):
    one = {"task":"Recheck this delivery", "recheck_of":"n003-work"}
    again = {"task":"Check the lookup after integration", "acceptance_cases":[_case("lookup")]}
    rt, _ = _verify_branch(tmp_path, one, repeat=again, changed=changed)
    try:
        verifiers = [w for w in rt.workers.values() if (w.dispatch_preflight or {}).get("recheck_of")]
        assert rt.workers["n002-work"].report.verdict == "PASS"
        assert len(verifiers) == (2 if changed else 1)
        assert len({w.dispatch_preflight["slice_base"] for w in verifiers}) == len(verifiers)
        assert all(w.delivery == 1 and "dispatch" not in _specs(rt,w) for w in verifiers)
        if not changed:
            assert any(e["existing"] == "n004-work" for e in rt.log.query(type="spawn_deduplicated"))
    finally:
        rt.log.close()


@pytest.mark.parametrize("explicit", [False, True])
def test_completed_recheck_closes_only_the_matching_earlier_partial_across_levels(tmp_path, explicit):
    retry = {"task":"Verify the integrated lookup"}
    retry.update({"recheck_of":"n003-work"} if explicit else {"acceptance_cases":[_case("lookup")]})
    rt, root = _verify_branch(tmp_path, retry, approve=True)
    try:
        assert root.report.verdict == "PASS"
        assert rt.workers["n002-work"].report.verdict == "PASS"
        assert rt.workers["n003-work"].report.verdict == "FAIL"
        assert rt.workers["n004-work"].report.verdict == "PASS"
        assert rt.workers["n005-reviewer"].report.verdict == "PASS"
        assert not rt.log.query(type="report_rejected")
        assert rt.workers["n004-work"].dispatch_preflight["recheck_of"]["delivery"] == 1
        dispatch = _specs(rt,rt.workers["n002-work"])["dispatch"]["properties"]
        assert dispatch["children"]["items"]["properties"]["recheck_of"]["type"] == "string"
    finally:
        rt.log.close()


@pytest.mark.parametrize("changed", [True, False])
def test_other_expectations_or_edits_after_recheck_do_not_satisfy_the_parent(tmp_path, changed):
    case = _case("lookup")
    if not changed:
        case["expected"] = "A different observable outcome"
    rt, parent = _verify_branch(tmp_path, {"task":"Another check", "acceptance_cases":[case]}, changed=changed)
    try:
        assert parent.report.verdict != "PASS"
        assert rt.workers["n004-work"].report.verdict == "PASS"
        assert any("n003-work" in item["missing"] for item in rt.log.query(type="report_pending"))
        assert not any(worker.template=="reviewer" for worker in rt.workers.values())
        item = _specs(rt, rt.workers["n002-work"])["dispatch"]["properties"]["children"]["items"]
        assert "enum" not in item["properties"]["recheck_of"]
        assert "n003-work" not in str(item)
    finally:
        rt.log.close()
