"""An existing candidate needs one clean probe and an independent review, not another team."""
import shutil
from threading import Event

import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import _case, _report, _scope
from test_requirement_plan import _specs

from forchat.workflows.delivery.delivery_commands import delivery_plan
from forchat.workflows.dispatch_plan import prepare_batch

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="Git worktrees required")

SEED = {"data.txt":"original", "test_data.py":"from pathlib import Path\nassert Path('data.txt').read_text() == 'original'"}
CHECK = ("run_checks", {"check_scope": _scope("data", "data.txt")})
DONE = _report("data")
GAP = ("report", {"summary": "Unimplemented behavior", "verdict": "FAIL", "unresolved": ["User requirement missing."]})


def _request(task="Check the clean checkout."):
    return {"task": task, "acceptance_cases": ["data"]}


def _start(*requests, wait=True):
    return ("dispatch", {"mode":"verify", "shared":"Keep the original checkout intact.",
                         "acceptance_cases":[_case("data")], "children": list(requests) or [_request()], "wait":wait})


def test_verification_is_a_choice_at_first_dispatch_only(tmp_path):
    runtime, root = _run(tmp_path, {"n001-root":[[GAP]]}, seed=SEED)
    try:
        tpl = runtime.wf.workers[root.template]
        dispatch = _specs(runtime, root)["dispatch"]
        assert set(dispatch["properties"]["mode"]["enum"]) == {"develop","verify"}
        assert "mode" not in dispatch["required"]
        primary = [_case("data"),_case("preview", visual=True)]
        overlap = {"mode":"verify", "acceptance_cases":primary,
                   "children":[{"task":"Repeat the whole acceptance", "acceptance_cases":["data","preview"]}]}
        children, plan = prepare_batch(runtime, root, tpl, overlap)
        assert plan["acceptance_cases"] == primary
        assert children[0]["acceptance_cases"][0]["name"] == "隔离准备"
        assert not any(c.get("required_image") for c in children[0]["acceptance_cases"])
        assert "preview" in overlap["children"][0]["acceptance_cases"]
        root.dispatch_preflight = {"acceptance_cases":[_case("data")]}
        assert _specs(runtime, root)["dispatch"] == dispatch
        with pytest.raises(ValueError, match="首次"):
            prepare_batch(runtime, root, tpl, _start()[1])
    finally:
        runtime.log.close()


def test_worker_reads_current_brief_without_retyping_a_work_id(tmp_path):
    from hashlib import sha256

    from forchat.workflows.dispatch_paths import worker_tool_paths
    from forchat.worktree import GitWorktreeFactory
    brief = "forchat-input/task-work-0123456789abcdef/brief.json"
    original = tmp_path/brief
    original.parent.mkdir(parents=True)
    original.write_bytes(b"current")
    other = "forchat-input/task-work-other/brief.json"
    (tmp_path/other).parent.mkdir(parents=True)
    (tmp_path/other).write_bytes(b"other")
    handoff = ((brief, sha256(b"current").hexdigest()),)
    factory = GitWorktreeFactory(tmp_path, tmp_path/".worktrees", handoff)
    path = {"path":"forchat-input/brief.json"}
    def resolve(op="read"):
        return worker_tool_paths({"slice_checkout":".worktrees/test"}, op, path,
                                 project=tmp_path, factory=factory)["path"]
    assert resolve() == brief
    for alias in (str(tmp_path/"forchat-input"/"brief.json"), "../../forchat-input/brief.json"):
        assert worker_tool_paths({"slice_checkout":".worktrees/test"}, "read", {"path":alias},
                                 project=tmp_path, factory=factory)["path"] == brief
    assert worker_tool_paths({"slice_checkout":".worktrees/test"}, "read",
                             {"path":"../../../forchat-input/brief.json"},
                             project=tmp_path, factory=factory)["path"] != brief
    assert resolve("write") != brief
    factory = GitWorktreeFactory(tmp_path, tmp_path/".worktrees", (*handoff,(other,sha256(b"other").hexdigest())))
    with pytest.raises(ValueError):
        resolve()
    factory = GitWorktreeFactory(tmp_path, tmp_path/".worktrees", handoff)
    original.write_bytes(b"changed")
    with pytest.raises(ValueError):
        resolve()


@pytest.mark.parametrize("verdict", ["PASS", "FAIL"])
def test_one_clean_owner_and_one_real_review_even_if_work_is_reworded(tmp_path, verdict):
    conclusion = DONE if verdict == "PASS" else GAP
    prompts = []
    rt, root = _run(tmp_path, {
        "n001-root": [
            [_start(_request(), _request("Re-check under another label."))],
            [("dispatch", {"children":[_request("Another verification before integration.")]})],
            [CHECK],
            [("wait", {"until":"all"})],
            [("dispatch", {"children":[_request("Independent verification with local cases.")]})],
            *([[DONE]] if verdict == "FAIL" else []),
            [conclusion],
        ],
        "n002-work": [
            [("dispatch", {"children":[_request("Recursively audit the same result.")]})],
            [CHECK], [DONE],
        ],
        "n003-reviewer": [[("run_checks", {})], [conclusion]],
    }, seed=SEED, before_turn=prompts.append)
    try:
        assert list(rt.workers) == ["n001-root","n002-work","n003-reviewer"]
        probe, reviewer = rt.workers["n002-work"], rt.workers["n003-reviewer"]
        assert probe.parent_id == reviewer.parent_id == root.id
        assert root.dispatch_preflight["verify_existing"] and probe.dispatch_preflight["verify_existing"]
        assert probe.delivery == reviewer.delivery == 1
        assert "dispatch" not in _specs(rt, probe)
        assert "dispatch" in _specs(rt, root)
        assert not rt.log.query(type="slice_merged") and not rt.log.query(type="fanout_nudge")
        assert root.dispatch_preflight["integration_base"] == delivery_plan(rt,root).commit
        assert reviewer.check_scope == root.check_scope
        assert reviewer.dispatch_preflight["acceptance_cases"] == [_case("data")]
        assert [e["worker_id"] for e in rt.log.query(type="checks_result") if e["passed"]] == [
            probe.id, root.id, reviewer.id]
        assert reviewer.report.verdict == root.report.verdict == verdict
        if verdict == "FAIL":
            assert rt.log.query(type="report_pending", worker_id=root.id)
            assert any("无需重复" in event.get("result","") for event in rt.log.iter_events("tools")
                       if event.get("tool") == "wait" and event["type"] == "tool_result")
        assert any("复验" in p and "n002-work" in p and "不能再派" in p for p in prompts)
    finally:
        rt.log.close()


def test_failing_integration_does_not_launch_or_sign(tmp_path):
    rt, root = _run(tmp_path, {
        "n001-root":[[_start()], [("run_checks", {"check_scope":{
            "checks":[{"name":"data","script":"test_bad.py"}], "candidate_files":["data.txt"]}})], [GAP]],
        "n002-work":[[CHECK],[DONE]],
    }, seed={**SEED,"test_bad.py":"raise SystemExit(1)"})
    try:
        assert root.dispatch_preflight["verify_existing"]
        assert any(e["worker_id"] == root.id and not e["passed"] for e in rt.log.query(type="checks_result"))
        assert not root.checks_passed and root.report.verdict == "FAIL"
        assert not any(w.template == "reviewer" for w in rt.workers.values())
    finally:
        rt.log.close()


def test_check_finishing_before_preparation_starts_review_only_when_both_ready(tmp_path):
    allow_probe = Event()
    owner_turns = []

    def before_turn(system):
        if "你的 worker id 是 n001-root" in system:
            owner_turns.append(True)
            if len(owner_turns) == 3:
                allow_probe.set()
        if "你的 worker id 是 n002-work" in system:
            assert allow_probe.wait(30)

    rt, root = _run(tmp_path, {
        "n001-root":[[_start(wait=False)], [CHECK], [("wait", {})], [("wait", {})], [DONE]],
        "n002-work":[[CHECK], [DONE]],
        "n003-reviewer":[[("run_checks", {})], [DONE]],
    }, seed=SEED, before_turn=before_turn)
    try:
        assert root.report.verdict == "PASS"
        assert [e["worker_id"] for e in rt.log.query(type="checks_result") if e["passed"]] == [
            root.id, "n002-work", "n003-reviewer"]
        assert len(rt.log.query(type="worker_created")) == 3
        assert not rt.log.query(type="spawn_rejected")
    finally:
        rt.log.close()


def test_probe_commit_cannot_reach_main_checkout(tmp_path):
    from _support import git
    def external_commit(system):
        if "你的 worker id 是 n002-work" in system:
            for tree in (tmp_path/"project/.worktrees/test").glob("*"):
                if (tree/"new.txt").exists():
                    return
                (tree/"new.txt").write_text("do not merge")
                git(tree, "add", "new.txt")
                git(tree, "-c","user.name=Test","-c","user.email=test@example.org","commit","-m","unexpected")
    rt, root = _run(tmp_path, {
        "n001-root":[[_start()], [GAP]],
        "n002-work":[[CHECK], [DONE]],
    }, seed=SEED,before_turn=external_commit)
    try:
        assert not (tmp_path/"project/new.txt").exists()
        assert not rt.log.query(type="slice_merged")
        assert rt.worktree_factory.revision(rt.workspace.root) == root.dispatch_preflight["integration_base"]
        assert not rt.workers["n002-work"].report or rt.workers["n002-work"].report.verdict != "PASS"
    finally:
        rt.log.close()


def test_read_only_probe_blocks_direct_staging_and_commit_but_still_allows_git_queries(tmp_path):
    rt, root = _run(tmp_path, {
        "n001-root":[[_start()], [GAP]],
        "n002-work":[[("bash", {"command":["git","status","--porcelain"]})],
                     [("bash", {"command":"git add -f .evidence/check.mjs"})],
                     [("bash", {"command":'git -c user.name="test" -c user.email="a@b" commit -m "freeze"; git log -1'})],
                     [GAP]],
    },seed=SEED)
    try:
        status, stage, commit = [e["result"] for e in rt.log.iter_events("tools")
                                 if e["type"] == "tool_result" and e.get("tool") == "bash"]
        assert "exit=0" in status
        assert "只读复验" in stage and "只读复验" in commit
        assert rt.worktree_factory.revision(rt.workspace.root) == root.dispatch_preflight["integration_base"]
    finally:
        rt.log.close()


def test_verify_mode_prepares_only_a_clean_environment_and_missing_checks(tmp_path):
    request = {"mode":"verify", "shared":"Use existing scripts.", "acceptance_cases":[_case("data")]}
    prompts = []
    rt, root = _run(tmp_path, {
        "n001-root":[[("dispatch", request)], [("wait", {})], [CHECK], [("wait", {})], [DONE]],
        "n002-work":[[CHECK], [_report("隔离准备")]],
        "n003-reviewer":[[("run_checks", {})], [DONE]],
    }, seed=SEED, before_turn=prompts.append)
    try:
        prep = rt.workers["n002-work"]
        for owner in (root.id,"n003-reviewer"):
            system = next(p for p in prompts if "你的 worker id 是 " + owner in p)
            assert "预置" in system and "端到端" in system and "初始状态" in system
        assert prep.dispatch_preflight["acceptance_cases"][0]["name"] == "隔离准备"
        assert not ({"browser", "dispatch"} & _specs(rt, prep).keys())
        assert root.report.verdict == "PASS"
        assert root.dispatch_preflight["acceptance_cases"] == [_case("data")]
        assert rt.workers["n003-reviewer"].report.verdict == "PASS"
    finally:
        rt.log.close()


def test_bad_install_git_and_missing_targets_are_identified_together(tmp_path):
    checks = [{"name":"install","script":"npm","args":["ci"]},
              {"name":"data","script":"git","args":["ls-files"]},
              {"name":"reference","script":"artifacts/n001-root-check.py"}]
    rt, root = _run(tmp_path, {
        "n001-root":[[_start()], [("run_checks", {"check_scope":{"checks":checks,
                                                                "candidate_files":["data.txt"]}})], [GAP]],
        "n002-work":[[CHECK],[DONE]],
    }, seed=SEED)
    try:
        assert not root.check_scope and not root.checks_passed
        error, = [e["result"] for e in rt.log.iter_events("tools") if e.get("tool") == "run_checks"
                  and e["type"] == "tool_result" and e["worker_id"] == root.id]
        for phrase in ("npm", "git", "artifacts/", "缺少 data", ".evidence/", "n002-work"):
            assert phrase in error
    finally:
        rt.log.close()


@pytest.mark.parametrize("requested,expected", [
    ("n001-root/verify/narrow.png", ".screenshots/n001-root/verify/narrow.png"),
    (".screenshots/n001-root/verify/narrow.png", ".screenshots/n001-root/verify/narrow.png"),
    ("docs/images/narrow.png", "docs/images/narrow.png"),
    ("n001-root/../out.png", "n001-root/../out.png"),
])
def test_browser_normalizes_worker_output_without_redirecting_product_assets(requested, expected):
    from types import SimpleNamespace

    from test_requirement_plan import _workflow

    from forchat.primitives.types import WorkerInstance
    from forchat.workflows.model_tools import model_call
    wf = _workflow()
    root = WorkerInstance("n001-root","root","Check preview")
    _, args = model_call(SimpleNamespace(wf=wf), root, wf.workers["root"], "browser",
                         {"action":"interact","output":requested})
    assert args["output"] == expected


def test_empty_repeated_scope_can_only_echo_the_original_timeout():
    from test_requirement_plan import _workflow

    from forchat.primitives.types import WorkerInstance
    from forchat.workflows.model_tools import model_call
    tpl = _workflow().workers["root"]
    worker = WorkerInstance("n001-root", "root", "Check", check_scope={"timeout_seconds":2400})
    operation = {"check_scope":{}, "timeout_seconds":2400}
    assert model_call(None, worker, tpl, "run_checks", operation) == ("run_checks", {})
    with pytest.raises(ValueError):
        model_call(None, worker, tpl, "run_checks", {**operation,"timeout_seconds":120})


def test_checks_accept_and_freeze_individual_timeout_budgets(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from forchat import checks
    from forchat.check_specs import check_scope_problem, grouped_scope
    from forchat.workflows.check_binding import check_scope_matches_call
    (tmp_path/"test.py").write_text("pass")
    entries = [{"name":"quick","script":"test.py","timeout_seconds":120,"args":["quick"]},
               {"name":"build","script":"test.py","timeout_seconds":1200,"args":["build"]},
               {"name":"default","script":"test.py","args":["default"]}]
    scope = {"checks":entries,"candidate_files":["data.txt"]}
    assert check_scope_problem(scope) is None
    for invalid in (False,0,-1,float("nan"),"90"):
        assert check_scope_problem({**scope,"checks":[{**entries[0],"timeout_seconds":invalid}]})
    changed = [{**entries[0],"timeout_seconds":300},*entries[1:]]
    assert not check_scope_matches_call(scope, {"checks":changed})
    observed = {}
    def run(cmd, *, timeout, **kw):
        observed[cmd[-1]] = timeout
        return SimpleNamespace(returncode=0,stdout="",stderr="")
    monkeypatch.setattr(checks.subproc,"run",run)
    checks.run_python_checks(entries,tmp_path,600)
    assert observed == {"quick":120,"build":1200,"default":600}
    pair = [{**x,"covers":["result"]} for x in (entries[0],changed[0])]
    assert len(grouped_scope({**scope,"checks":pair})["checks"]) == 2


@pytest.mark.parametrize("variant", ["normal","explicit","changed-passing-probe","other-args","candidate-change"])
def test_correct_a_failed_probe_from_the_same_owner_without_committing_it(tmp_path, variant):
    """An isolated test can pass on its fixture and fail in the product tree."""
    bad, sibling = ".evidence/verify.py", ".evidence/other.py"
    original = "from pathlib import Path\nassert '.worktrees' in Path.cwd().parts"
    fixed = "from pathlib import Path\nassert Path('data.txt').read_text() == 'original'"
    entries = [{"name":"check-product","script":bad}, {"name":"second","script":sibling}]
    scope = {"checks":[{**c,"covers":["data"]} for c in entries],"candidate_files":["data.txt","ignored.txt"]}
    local = ("run_checks", {"checks":entries, "candidate_files":[bad,sibling]})
    repaired = ("run_checks", {"checks":[{**entries[0],"args":["extra"] if variant=="other-args" else []}],
                               "candidate_files":[bad]})
    report = ("report", {**DONE[1],"artifacts":[bad,sibling]})
    delta = ("report", {**DONE[1],"artifacts":[bad]})
    retry = {}
    succeeds = variant in ("normal","explicit")
    scripts = {
        "n001-root":[[_start()], [("run_checks", {"check_scope":scope})],
            [("send", {"worker_id":"n002-work","message":"Correct the first check only."})],
            [("wait", {})], [("run_checks",retry)], *([[("wait",{})],[DONE]] if succeeds else [[GAP]])],
        "n002-work":[[("write",{"path":bad,"content":original}),("write",{"path":sibling,"content":fixed})],
            [local],[report],[("write",{"path":bad,"content":fixed})],[repaired],[delta]],
    }
    if succeeds:
        scripts["n003-reviewer"] = [[("run_checks",{})],[DONE]]
    tree = tmp_path/"project"

    def bind(system):
        if "你的 worker id 是 n001-root" not in system:
            return
        if not (tree/"ignored.txt").exists():
            (tree/"ignored.txt").write_text("unchanged")
        for file in (tree/".worktrees/test").glob("*/"+bad):
            for source,check in zip(entries,scope["checks"]):
                check["script"] = (file.parents[1]/source["script"]).relative_to(tree).as_posix()
            if variant == "explicit":
                from _support import git
                retry["check_revision"] = git(tree,"rev-parse","HEAD").strip()
            if file.read_text() == fixed:
                if variant == "candidate-change":
                    (tree/"ignored.txt").write_text("not the same candidate")
                if variant == "changed-passing-probe":
                    (file.parents[1]/sibling).write_text(fixed+"\nprint(1)")

    rt, root = _run(tmp_path, scripts, before_turn=bind,
                    seed={**SEED,".gitignore":".evidence/\nignored.txt\n"})
    try:
        assert (root.report.verdict=="PASS") is succeeds
        assert not rt.log.query(type="slice_merged")
        assert rt.workers["n002-work"].delivery == 2
        assert ("n003-reviewer" in rt.workers) is succeeds
        assert [e["passed"] for e in rt.log.query(type="checks_result",worker_id=root.id)] == (
            [False,True] if succeeds else [False])
        if succeeds:
            assert rt.workers["n003-reviewer"].check_scope == root.check_scope
            assert rt.workers["n003-reviewer"].report.check_receipt == root.report.check_receipt
    finally:
        rt.log.close()
