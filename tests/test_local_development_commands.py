"""Local project commands are not implicitly delivery receipts."""
import json
import os

import pytest
from test_requirement_plan import _specs
from test_shared_task_board import _close, _invoke, _publisher, _runtime

from forchat.isolation import LocalDevelopment, isolation_scope, workspace_scope
from forchat.workflows.command_scope import ScopedCommand
from forchat.workflows.delivery.delivery_commands import DeliveryPlan
from forchat.workflows.delivery.delivery_inputs import same_declaration


@pytest.fixture()
def local(tmp_path):
    rt = _runtime(tmp_path)
    rt.isolation = LocalDevelopment()
    root = _publisher(rt)
    try:
        with workspace_scope(rt.workspace.root), isolation_scope(rt.isolation):
            yield rt, root
    finally:
        _close(rt)


def test_terminal_before_dispatch_and_after_assignment(local):
    rt, root = local
    model_tools = _specs(rt, root)
    assert {"write", "edit"} <= model_tools.keys()
    args = model_tools["bash"]["properties"]
    assert {"cwd", "preview", "expected_exit", "background"} <= args.keys()
    assert not args["command"].get("enum")
    (rt.workspace.root / "src").mkdir()
    for cmd, params in [
        (["git", "status", "--short"], {}),
        (["node", "--version"], {"cwd": "src"}),
        (["python", "-c", "print('local')"], {}),
    ]:
        assert "exit=0" in _invoke(rt, root, "bash", command=cmd, **params)
    assert not any(x.get("delivery_command") for x in rt.log.query(type="tool_result"))
    denied = _invoke(rt, root, "bash", command=["git", "status"], cwd="../")
    assert "越界" in denied
    assert "敏感" in _invoke(rt, root, "read", path=".env")


def test_no_per_role_argv_filter(local):
    rt, root = local
    dispatched = []
    rt.external["bash"] = rt.external["bash"][0], lambda *a, **k: dispatched.append(True) or "exit=0"
    for name in rt.wf.workers:
        worker = root if name == "root" else rt._create_worker(name, name, root, 1)
        if "bash" not in rt.wf.workers[name].tools:
            continue
        assert "cwd" in _specs(rt, worker)["bash"]["properties"]
        for cmd in ["Get-Location", ["npm", "test"], ["npm", "run", "lint"],
                    ["npm", "run", "verify:win", "--", "--build-commit", "7654dd4d"],
                    ["npm", "run", "release:win"]]:
            dispatched.clear()
            result = _invoke(rt, worker, "bash", command=cmd)
            assert dispatched, (name, cmd, result)


def test_first_dispatch_accepts_the_actual_checkout_not_arbitrary_commits(local):
    from forchat.workflows.dispatch_commits import checkpoint_for_batch

    rt, parent = local
    head = rt.worktree_factory.revision(rt.workspace.root)
    template = rt.wf.workers[parent.template]
    for ref in (head, head[:9]):
        assert checkpoint_for_batch(rt, parent, template, [{"template":"work"}], {"from_commit":ref}) is None
    with pytest.raises(ValueError, match="from_commit"):
        checkpoint_for_batch(rt, parent, template, [{"template":"work"}], {"from_commit":"0"*40})


def test_compound_package_command_runs_with_a_clear_evidence_boundary(local):
    from forchat.workflows.delivery.runtime_project_commands import prepare_shell

    rt, root = local
    template = rt.wf.workers[root.template]
    submitted = {"command": "npm run build; npm run package:win 2>&1 | Select-Object -Last 20"}
    args, plan, ordinary, _, refusal, note = prepare_shell(rt, template, root, submitted, DeliveryPlan(), False)
    assert args == submitted and not plan and ordinary and not refusal
    assert "保留已有产物" in note and "observe_outputs" in note


def test_coordinator_git_history_is_observed_but_never_signs_a_review(local):
    from forchat.powershell_session import worker_shell_scope
    from forchat.workflows.delivery.delivery_commands import delivery_plan
    from forchat.workflows.slice_reconciliation import before_integration
    from forchat.worktree import git_at

    rt, root = local
    project = rt.workspace.root
    initial = rt.worktree_factory.revision(project)
    root.dispatch_preflight = {"integration_base":initial}
    with worker_shell_scope():
        (project / "design.md").write_text("Interface overview", encoding="utf8")
        for cmd in (["git", "add", "--", "design.md"], ["git", "commit", "-m", "architecture"]):
            reply = _invoke(rt, root, "bash", command=cmd)
            assert "exit=0" in reply, reply
        first = rt.worktree_factory.revision(project)
        assert first != initial and delivery_plan(rt, root).commit == first
        (project / "release.json").write_text("{}", encoding="utf8")
        reply = _invoke(rt, root, "bash",
                        command="git add -- release.json; git commit -m record; git rev-parse HEAD")
        assert "exit=0" in reply, reply
        last = rt.worktree_factory.revision(project)
        assert last != first and delivery_plan(rt, root).commit == last
        assert before_integration(rt, root) == ""
        assert not root.report and not root.check_receipt and not rt.log.query(type="slice_merged")
        # A local change outside this Worker's command must still be caught,
        # even if the next terminal instruction creates another real commit.
        assert git_at(project, "commit", "--allow-empty", "-m", "external", timeout=12).returncode == 0
        response = _invoke(rt, root, "bash", command=["git", "commit", "--allow-empty", "-m", "next"])
        assert "exit=0" in response
        assert delivery_plan(rt, root).commit == last
        assert "未签收" in before_integration(rt, root)


def test_local_commit_merge_and_release_record_allow_real_checks_then_review(tmp_path):
    from _support import git
    from test_requirement_driven import _report, _write_and_commit

    from forchat.worktree import initialize_snapshot_repository

    project = tmp_path / "project"
    project.mkdir()
    initialize_snapshot_repository(project, empty=True)
    branch = git(project, "branch", "--show-current")
    git(project, "switch", "-c", "coverage")
    (project / "audit.md").write_text("Check input", encoding="utf8")
    git(project, "add", "--", "audit.md")
    git(project, "commit", "-m", "audit")
    git(project, "switch", branch)
    check = ("run_checks", {"check_scope":{"candidate_files":["app.txt"],
                                            "checks":[{"name":"export", "script":"test_export.py"}]}})
    passed = _report("export")
    command = ["python", "test_export.py"]
    flows = {
        "n001-root": [
            [("dispatch", {"children":[{"task":"Export","acceptance_cases":["export"]}],"wait":True})],
            _write_and_commit("design", {"design.md":"Interface decisions"}),
            [("bash", {"command":["git", "merge", "--no-ff", "coverage", "-m", "merge audit"]})],
            _write_and_commit("release", {"release.md":"Release evidence"}),
            [("bash", {"command":command})], [check],
            [("dispatch", {"children":[{"template":"reviewer", "task":"Review export"}],"wait":True})],
            [passed]],
        "n002-work": [
            _write_and_commit("export", {"app.txt":"7", "test_export.py":
                "from pathlib import Path\nassert Path('app.txt').read_text()=='7'\n"}),
            [check], [("report", {**passed[1], "delivery_commands":[command]})]],
        "n003-reviewer": [[("run_checks", {})], [passed]],
    }
    rt = _runtime(tmp_path, flows)
    rt.isolation = LocalDevelopment()
    try:
        root = rt.start("Deliver a checked export")
        assert root.report.verdict == rt.workers["n003-reviewer"].report.verdict == "PASS"
        assert len(rt.log.query(type="integration_advanced")) == 3
        receipt, = [e["delivery_command"] for e in rt.log.query(type="tool_result") if e.get("delivery_command")]
        assert receipt["commit"] == git(project, "rev-parse", "HEAD")
    finally:
        _close(rt)


def test_history_gap_returns_its_actual_blocker_not_another_command_list(local):
    from forchat.workflows.delivery.delivery_commands import delivery_plan
    from forchat.workflows.delivery.delivery_records import INTEGRATION_GAP
    from forchat.workflows.self_repair import _evidence_source

    rt, root = local
    root.dispatch_preflight = {"integration_base":rt.worktree_factory.revision(rt.workspace.root)}
    assert not _evidence_source(rt, root, INTEGRATION_GAP)
    rt.log.append("slice_merged", worker_id=root.id, delivery=root.delivery, owner="other", owner_delivery=1,
                  previous="unobserved", head="untracked", target="merged")
    assert delivery_plan(rt, root).pending == INTEGRATION_GAP
    result = _invoke(rt, root, "run_checks")
    assert INTEGRATION_GAP in result and "待执行的交付命令" not in result
    assert _evidence_source(rt, root, INTEGRATION_GAP)


def test_worktree_proofs_use_real_objects_even_with_a_local_replacement(local):
    from _support import git

    rt, _ = local
    folder = rt.workspace.root
    base = git(folder, "rev-parse", "HEAD")
    (folder / "interface.md").write_text("contract", encoding="utf8")
    git(folder, "add", "--", "interface.md")
    git(folder, "commit", "-m", "contract")
    head = git(folder, "rev-parse", "HEAD")
    git(folder, "replace", head, base)
    assert rt.worktree_factory.contains(base, head)
    assert rt.worktree_factory.commit_paths(folder, head, base=base) == {"interface.md"}
    assert git(folder, "show", head + ":interface.md") == "contract"
    assert git(folder, "rev-parse", "refs/replace/" + head) == base


def test_build_receipt_tracks_nested_directory_files_and_changes(local):
    rt, root = local
    from forchat.command_result import observe_command
    from forchat.tools._command_witness import CommandWitness

    base = rt.workspace.root
    args = {"command": ["npm", "run", "build"],
            "observe_outputs": ["dist/electron", "dist/renderer", "dist/build-provenance.json"]}
    entry = ScopedCommand(tuple(args["command"]), tuple((p, None) for p in args["observe_outputs"]))
    files = {"dist/electron/main.cjs", "dist/renderer/assets/app.js", "dist/build-provenance.json"}
    with observe_command(rt.log, root, {"ts": 1.0, "tool_call_id": "test", "tool":"bash"}) as execution:
        witness = CommandWitness(base, args["observe_outputs"], True)
        for name in files:
            file = base / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("hello", encoding="utf8")
        witness.finish(exit_code=0)
    plan = DeliveryPlan(commit="a"*40, commands=(entry,))
    receipt = plan.receipt(args, "$ npm run build\ncwd=.\nexit=0\nstdout:\n", execution)
    assert not receipt["missing"] and set(receipt["outputs"]) == files
    assert same_declaration(receipt, entry)
    plan = DeliveryPlan(commit=plan.commit, commands=(entry,), output_proofs=receipt["outputs"],
                        directories=receipt["directories"])
    assert plan.candidate_problem(base) == ""
    updated = plan.with_output_candidates({"check_scope": {"candidate_files":["dist/electron"]}})
    assert set(updated["check_scope"]["candidate_files"]) == files
    (base / "dist/renderer/new.txt").write_text("unexpected", encoding="utf8")
    assert plan.candidate_problem(base)
    assert json.dumps(receipt)


@pytest.mark.skipif(os.name != "nt", reason="Windows native write guard")
def test_persistent_terminal_allows_local_build_but_not_sibling_writes(local):
    from forchat.powershell_session import worker_shell_scope

    rt, root = local
    base = rt.workspace.root
    (base / "sub").mkdir()
    (base / "check.cjs").write_text("""
const fs = require("fs");
fs.writeFileSync("inside.txt", "ok");
try { fs.writeFileSync("../sibling.txt", "unexpected"); process.exit(1); }
catch (e) { if (!["EPERM","EACCES"].includes(e.code)) throw e; }
""", encoding="utf8")
    with worker_shell_scope():
        result = _invoke(rt, root, "bash", command=["node", "check.cjs"])
        assert "exit=0" in result, result
        assert (base/"inside.txt").read_text() == "ok" and not (base.parent/"sibling.txt").exists()
        _invoke(rt, root, "bash", command="$env:FC_SMOKE='retained'; Set-Location sub")
        got = _invoke(rt, root, "bash", command="Write-Output $env:FC_SMOKE; (Get-Location).ProviderPath")
        assert "retained" in got and str(base/"sub") in got


@pytest.mark.skipif(os.name != "nt", reason="Windows Electron caches")
def test_install_and_packaging_derive_the_same_worker_cache(local):
    from forchat.powershell_session import worker_shell_scope

    rt, root = local
    base = rt.workspace.root
    (base / "cache.cjs").write_text("""
const path = require("node:path");
const assert = require("node:assert/strict");
const expected = path.join(process.env.LOCALAPPDATA, "electron", "Cache");
assert.equal(expected, process.env.electron_config_cache);
assert.equal(expected, process.env.ELECTRON_CACHE);
assert.equal(path.relative(process.cwd(), expected).split(path.sep)[0], ".forchat-sandbox-tmp");
""", encoding="utf8")
    original = os.environ.get("LOCALAPPDATA")
    with worker_shell_scope():
        result = _invoke(rt, root, "bash", command=["node", "cache.cjs"])
        assert "exit=0" in result, result
    assert os.environ.get("LOCALAPPDATA") == original


def test_node_test_runner_and_explicit_isolation_have_the_same_test_file(local):
    from forchat.check_specs import prepare_check_scope
    from forchat.checks import run_python_checks
    from forchat.isolation import command_scope
    from forchat.node_check_entries import suite_inputs
    from forchat.powershell_session import worker_shell_scope

    rt, root = local
    (rt.workspace.root / "demo.test.mjs").write_text(
        "import {test} from 'node:test';test('test-runner-ok',()=>{});", encoding="utf8")
    with worker_shell_scope():
        for options in ([], ["--test-isolation=none"]):
            argv = ["node","--test",*options,"demo.test.mjs"]
            assert suite_inputs(argv) == ["demo.test.mjs"]
            if not options:
                result = _invoke(rt,root,"bash",command=argv)
                assert "exit=0" in result and "test-runner-ok" in result, result[:550]
    assert suite_inputs(["node","--test","--test-isolation=unknown","demo.test.mjs"]) is None
    scope = prepare_check_scope({
        "candidate_files": ["demo.test.mjs"], "checks": [{"script": "demo.test.mjs"}],
    }, rt.workspace.root)
    with command_scope("run_checks"):
        registered = run_python_checks(scope["checks"], rt.workspace.root, 20)
    assert registered["status"] == "pass", registered["checks"][0]["stderr"] or registered["checks"][0]["stdout"]
    assert "test-runner-ok" in registered["checks"][0]["stdout"]


def test_javascript_fixture_may_clean_up_its_child_but_not_desktop_processes():
    from forchat.tools._process_cleanup import guarded_powershell

    snippet = """@'
const cp = require("child_process");
function probe(fn) { const child = fn(); setTimeout(()=> child.kill(),500); }
probe(()=>cp.spawn(process.execPath,["test.cjs"]));
'@ | Set-Content -Encoding UTF8 probe.cjs; node probe.cjs"""
    assert guarded_powershell(snippet, persistent_local=True)[1] is None
    direct = snippet.replace("function probe(fn) { const child = fn(); setTimeout(()=> child.kill(),500); }",
                             "const job=cp.spawn(process.execPath, ['demo.js']);\n"
                             "cp.spawnSync('taskkill',['/PID',String(job.pid),'/T','/F']);")
    assert guarded_powershell(direct, persistent_local=True)[1] is None
    assert guarded_powershell(direct.replace("job.pid", "unknown.pid"), persistent_local=True)[1]
    for unsafe in (snippet.replace("child.kill()", "process.kill(123)"), snippet+"; taskkill /IM node.exe"):
        assert guarded_powershell(unsafe, persistent_local=True)[1]


def test_idle_service_uses_owner_deadline_and_explicit_timeout_wins(local):
    import time

    from forchat.workflows.delivery.runtime_project_commands import prepare_shell

    rt, root = local
    rt.run_deadline = time.time() + 900
    for explicit in (None, 8):
        args = {"command":"node server.cjs"}
        if explicit:
            args["timeout_seconds"] = explicit
        prepared, plan, ordinary, _, refusal, _ = prepare_shell(
            rt, rt.wf.workers[root.template], root, args, DeliveryPlan(), True)
        assert ordinary and not plan and not refusal
        if explicit:
            assert prepared["timeout_seconds"] == explicit
        else:
            assert 890 < prepared["timeout_seconds"] <= 900


def test_browser_false_collect_flag_does_not_lose_the_original_checkpoint():
    from forchat.model_actions import action_call

    source = {"action":"interact", "actions":[{"type":"click","selector":"#toggle"}],
              "collect_only":False,"checkpoints":'["view"]'}
    op, data = action_call("browser", source, {"page_interact"})
    assert op == "page_interact" and data["checkpoints"] == ["view"] and "collect_only" not in data
    with pytest.raises(ValueError, match="collect_only"):
        action_call("browser", {**source,"collect_only":True}, {"page_interact"})
