"""A Workbench follow-up keeps the owner and binds a revised executable plan."""
import hashlib
import json
from copy import deepcopy

from forchat.command_result import WORKBENCH_PACKAGE_BINDING
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build
from forchat.workflows.delivery.workbench_revision import (
    current_workbench_signoff,
    prepare_workbench_revision,
)
from forchat.workflows.dispatch_acceptance import before_command
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository


def test_auxiliary_workbench_build_unlocks_its_frozen_successor(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "project")
    project = workspace.root
    (project / ".gitignore").write_text("/bundle\n", encoding="utf8")
    (project / "runner.py").write_text(
        "from pathlib import Path\nimport sys\n"
        "if sys.argv[1] == 'build': Path('bundle').write_bytes(b'built')\n"
        "else: assert Path('bundle').read_bytes() == b'built'\n", encoding="utf8")
    initialize_snapshot_repository(project)
    run = tmp_path / "run"
    factory = GitWorktreeFactory(project, project / ".worktrees" / run.name)
    commands = {
        "build": ["python", "runner.py", "build"],
        "inspect": ["python", "runner.py", "inspect"],
    }
    stages = [
        {"name": "build", "setup": "Build checkout", "expected": "Produces bundle", "command": commands["build"],
         "inputs": ["runner.py"], "outputs": ["bundle"]},
        {"name": "inspect", "setup": "Read bundle", "expected": "Matches candidate", "command": commands["inspect"],
         "inputs": ["runner.py", "bundle"], "after": ["build"]},
    ]
    tools = build()
    workflow = WorkflowDef.from_dict({"name": "heavy", "entry": "delivery_lead", "limits": {"shared_workspace": True},
        "workers": {
            "delivery_lead": {"role": "Coordinate", "tools": ["spawn", "report"], "can_spawn": ["workbench"],
                              "require_delegated_pass": True},
            "workbench": {"role": "Check", "tools": ["bash", "report"], "implementation_worktree": True,
                          "dispatch_acceptance": "commands"},
        }}, tmp_path, known_tools=set(tools))
    report = tool_chunks([("report", {"verdict": "PASS", "summary": "Checked"})])
    responder = TemplateResponder({"delivery_lead": [tool_chunks([("spawn", {
        "template": "workbench", "dedupe_key": "owner:inspect-build", "task": "Inspect build", "wait": True,
        "acceptance_cases": stages,
    })]), report], "workbench": [*(tool_chunks([("bash", {"command": argv})]) for argv in commands.values()),
                                   report]})
    runtime = Runtime(workflow, FakeProvider(responder), run, workspace=workspace,
                      worktree_factory=factory, guard=Policy(project).check, external_tools=tools)
    (run / WORKBENCH_PACKAGE_BINDING).write_text("{}", encoding="utf8")
    try:
        parent = runtime.start("Build and inspect without preparing an installer")
        child = runtime.workers["n002-workbench"]
        assert parent.report.verdict == child.report.verdict == "PASS"
        assert set(child.report.stage_receipts) == {"build", "inspect"}
        assert "source_commit" not in child.report.stage_receipts["build"]
        assert not runtime.log.query(type="acceptance_case_blocked")
    finally:
        runtime.log.close()


def test_delivery_retires_failed_auxiliary_scope_against_same_candidate(tmp_path):
    from forchat.workflows.slice_reconciliation import superseded_deliveries

    workspace = RunWorkspace.at(tmp_path / "project")
    project = workspace.root
    (project / ".gitignore").write_text("/bundle\n", encoding="utf8")
    (project / "runner.py").write_text(
        "from pathlib import Path\nimport sys\n"
        "if 'build' in sys.argv: Path('bundle').write_bytes(b'built')\n"
        "if 'verify' in sys.argv: assert Path('bundle').read_bytes() == b'built'\n", encoding="utf8")
    initialize_snapshot_repository(project)
    run = tmp_path / "run"
    factory = GitWorktreeFactory(project, project / ".worktrees" / run.name)
    head = factory.revision(project)
    stages = [
        {"name": "build", "setup": "Build checkout", "expected": "Produces bundle",
         "command": ["python", "runner.py", "build"], "inputs": ["runner.py"], "outputs": ["bundle"]},
        {"name": "verify", "setup": "Verify bundle", "expected": "Matches source",
         "command": ["python", "runner.py", "verify"], "inputs": ["runner.py", "bundle"], "after": ["build"]},
    ]
    tools = build()
    workflow = WorkflowDef.from_dict({"name": "heavy", "entry": "delivery_lead", "limits": {"shared_workspace": True},
        "workers": {
            "delivery_lead": {"role": "Coordinate", "tools": ["spawn", "run_checks", "report"],
                              "can_spawn": ["workbench"], "require_delegated_pass": True},
            "workbench": {"role": "Check", "tools": ["bash", "report"], "implementation_worktree": True,
                          "dispatch_acceptance": "commands", "owner_stages": {"owner:build": {"build": [], "verify": ["build"]}}},
        }}, tmp_path, known_tools=set(tools))
    old, replacement = "n002-workbench", "n003-workbench"
    retirement = {"owner": old, "head": head, "target": head, "superseded_by": replacement,
                  "reason": "The release builder now performs the actual build and verifies its result."}

    def spawn(owner):
        assigned = stages if owner == "owner:build" else [{**stages[0], "name": "authoring-compile"}]
        return tool_chunks([("spawn", {"template": "workbench", "dedupe_key": owner,
                                      "task": f"Run {owner}", "wait": True, "acceptance_cases": assigned})])

    def check(decision):
        return tool_chunks([("run_checks", {"slice_exclusions": [decision], "checks": [{"script": "runner.py"}]})])

    passed = tool_chunks([("report", {"verdict": "PASS", "summary": "Verified candidate"})])
    responder = TemplateResponder({"delivery_lead": [spawn("owner:scaffold"), spawn("owner:build"), passed,
        check({**retirement, "target": "f" * 40}), check({**retirement, "owner": replacement}),
        check(retirement), passed], "workbench": [
        tool_chunks([("report", {"verdict": "FAIL", "summary": "Older scaffold could not execute"})]),
        *(tool_chunks([("bash", {"command": stage["command"]})]) for stage in stages), passed]})
    runtime = Runtime(workflow, FakeProvider(responder), run, workspace=workspace,
                      worktree_factory=factory, guard=Policy(project).check, external_tools=tools)
    try:
        parent = runtime.start("Retire the auxiliary check using current accepted build evidence")
        assert parent.report.verdict == "PASS"
        assert runtime.workers[old].report.verdict == "FAIL"
        event, = runtime.log.query(type="delivery_scope_superseded")
        assert event["target"] == head and event["replacement"] == replacement
        assert runtime.log.query(type="report_rejected", worker_id=parent.id)[0]["reason"] == "delegated_pass"
        wrong_target, protected = runtime.log.query(type="tool_rejected", worker_id=parent.id)
        assert "当前原工作树 HEAD 与整合提交" in wrong_target["detail"]
        assert "只能由工程统筹退役其已失败的辅助 Workbench" in protected["detail"]
        assert superseded_deliveries(runtime, parent) == {old}
        checkout = project / runtime.workers[replacement].dispatch_preflight["slice_checkout"]
        (checkout / "bundle").write_bytes(b"changed")
        assert not superseded_deliveries(runtime, parent)
    finally:
        runtime.log.close()


def test_same_owner_renews_frozen_packaging_stages(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "project")
    root = workspace.root
    (root / ".gitignore").write_text("/bundle\n/portable.zip\n/installer\n", encoding="utf8")
    (root / "source").write_bytes(b"current artifact")
    (root / "runner.py").write_text(
        "from pathlib import Path\n"
        "import sys, zipfile\n"
        "stage = sys.argv[1]\n"
        "if stage == 'old-portable':\n"
        "    raise SystemExit('Compress-Archive: missing archive module')\n"
        "if stage == 'build':\n"
        "    Path('bundle').write_bytes(Path('source').read_bytes())\n"
        "if stage == 'new-portable':\n"
        "    with zipfile.ZipFile('portable.zip', 'w') as package:\n"
        "        package.write('bundle')\n"
        "if stage == 'package':\n"
        "    Path('installer').write_bytes(Path('portable.zip').read_bytes())\n"
        "if stage == 'verify':\n"
        "    with zipfile.ZipFile('installer') as package:\n"
        "        assert package.read('bundle') == Path('source').read_bytes()\n",
        encoding="utf8",
    )
    initialize_snapshot_repository(root)
    factory = GitWorktreeFactory(root, root / ".worktrees" / "run")
    source_commit = factory.revision(root)

    def stage(name, argument, inputs, outputs=(), after=()):
        return {"name": name, "setup": "Use the assigned checkout", "expected": "Actual execution exits 0",
                "command": ["python", "runner.py", argument], "inputs": ["runner.py", *inputs],
                "outputs": list(outputs), "after": list(after)}

    stages = [
        stage("build", "build", ["source"], ["bundle"]),
        stage("portable", "old-portable", ["bundle"], ["portable.zip"], ["build"]),
        stage("package", "package", ["bundle", "portable.zip"], ["installer"], ["build", "portable"]),
        stage("verify", "verify", ["source", "installer"], after=["package"]),
    ]
    revised = deepcopy(stages)
    revised[1]["command"] = ["python", "runner.py", "new-portable"]
    phantom = deepcopy(revised)
    phantom[-1]["inputs"].append("release/never-generated-manifest.json")
    weaker = deepcopy(revised)
    weaker[2]["after"].remove("portable")
    changed_stage = deepcopy(revised)
    changed_stage[1]["outputs"] = ["../foreign.zip"]
    tools = build()
    workflow = WorkflowDef.from_dict({"name": "heavy", "entry": "delivery_lead",
        "limits": {"shared_workspace": True}, "workers": {
            "delivery_lead": {"role": "Schedule", "tools": ["spawn", "wait_workers", "read_worker_report", "report"],
                              "can_spawn": ["workbench"],
                              "require_delegated_pass": True},
            "workbench": {"role": "Build", "tools": ["bash", "report"], "implementation_worktree": True,
                          "dispatch_acceptance": "commands",
                          "owner_stages": {"owner:build": {case["name"]: [] for case in stages}}},
        }}, tmp_path, known_tools=set(tools))
    worker_id = "n002-workbench"
    send = {"worker_id": worker_id, "after_delivery": 1, "message": "Use the new approved portable command"}
    repeated = {**send, "after_delivery": 2, "message": "Recheck the already signed package without changing it"}

    def revision(cases, commit=source_commit):
        return tool_chunks([("send_worker", {**send, "command_plan": {
            "source_commit": commit, "acceptance_cases": cases}})])

    def command(case):
        return tool_chunks([("bash", {"command": case["command"]})])

    passed = tool_chunks([("report", {"verdict": "PASS", "summary": "Verified package"})])
    responder = TemplateResponder({
        "delivery_lead": [
            tool_chunks([("spawn", {"template": "workbench", "task": "Package", "dedupe_key": "owner:build",
                                    "acceptance_cases": stages, "wait": True})]),
            revision(revised, "f" * 40), revision(changed_stage), revision(weaker), revision(phantom),
            revision(revised),
            tool_chunks([("wait_workers", {"worker_ids": [worker_id]})]),
            tool_chunks([("send_worker", repeated)]),
            tool_chunks([("send_worker", {**repeated, "command_plan": {
                "source_commit": source_commit, "acceptance_cases": revised}})]),
            tool_chunks([("read_worker_report", {"worker_id": worker_id})]),
            passed,
        ],
        "workbench": [
            command(stages[0]), command(stages[1]),
            tool_chunks([("report", {"verdict": "FAIL", "summary": "Old archive command failed"})]),
            command(stages[1]), command(stages[0]), command(revised[1]), command(revised[2]), command(revised[3]), passed,
        ],
    })
    run = tmp_path / "run"
    runtime = Runtime(workflow, FakeProvider(responder), run, workspace=workspace,
                      worktree_factory=factory, guard=Policy(root).check, external_tools=tools)
    (run / WORKBENCH_PACKAGE_BINDING).write_text(json.dumps({"installed": {"workbench_package": {
        "command": stages[2]["command"], "output": "installer", "portable_input": "portable.zip",
    }}}), encoding="utf8")
    try:
        runtime.start("Rebind the portable command on the same candidate")
        child = runtime.workers[worker_id]
        assert child.delivery == 2 and child.report.verdict == "PASS"
        headers = runtime.log.query(type="round_start", worker_id=worker_id)
        assert {row["delivery"] for row in headers} == {1, 2}
        assert len({(r["system_sha256"], r["tools_sha256"]) for r in headers}) == 1
        conversation = runtime.load_worker_state(worker_id)["messages"]
        assert "new-portable" not in conversation[0]["content"]
        assert sum("new-portable" in str(m.get("content")) for m in conversation[1:] if m["role"] == "user") == 1
        assert len(runtime.workers) == 2 and runtime.workers["n001-delivery_lead"].report.verdict == "PASS"
        signed = child.report.stage_receipts
        assert signed["build"]["delivery"] == 1
        assert all(signed[name]["delivery"] == 2 for name in ("portable", "package", "verify"))
        assert all(signed[name]["source_commit"] == source_commit for name in ("build", "portable", "package"))
        build_output = next(iter(signed["build"]["outputs"].values()))
        assert build_output == hashlib.sha256(b"current artifact").hexdigest()
        rebound, = runtime.log.query(type="workbench_plan_rebound")
        assert rebound["invalidated_stages"] == ["package", "portable", "verify"]
        assert rebound["source_commit"] == source_commit and rebound["delivery"] == 2
        queued, = [row for row in runtime.log.query(type="worker_message_queued") if row.get("command_plan")]
        assert queued["worker_id"] == worker_id and queued["delivery"] == 2
        refusals = [row["result"] for row in runtime.log.iter_events("tools")
                    if row["type"] == "tool_result" and row["tool"] == "send_worker"
                    and row["result"].startswith("错误：")]
        assert len(refusals) == 4
        assert any("当前干净提交" in value for value in refusals)
        assert any("原工作树中的相对文件路径" in value for value in refusals)
        assert any("原验收阶段、预期结果和前置依赖" in value for value in refusals)
        assert any("never-generated-manifest.json" in value for value in refusals)
        reused = [row["result"] for row in runtime.log.iter_events("tools")
                  if row["type"] == "tool_result" and row["tool"] == "send_worker"
                  and "本次未续派" in row["result"]]
        assert len(reused) == 2 and all("read_worker_report" in result for result in reused)
        assert len([event for event in runtime.log.query(type="acceptance_case_failed")
                    if event["case"] == "portable"]) == 1
        assert len(runtime.log.query(type="acceptance_case_reused")) == 1
    finally:
        runtime.log.close()

    reopened = Runtime(workflow, FakeProvider([]), run, workspace=workspace, worktree_factory=factory, restore=True)
    try:
        worker = reopened.workers[worker_id]
        assert worker.dispatch_preflight["acceptance_commit"] == source_commit
        assert worker.acceptance_receipts == signed
        checkout = root / worker.dispatch_preflight["slice_checkout"]
        assert current_workbench_signoff(reopened, worker)
        new_plan = prepare_workbench_revision(reopened, reopened.workers["n001-delivery_lead"], worker, 2, {
            "source_commit": source_commit, "acceptance_cases": stages,
        })
        assert not current_workbench_signoff(reopened, worker, new_plan)
        bundle = checkout / "bundle"
        bundle.write_bytes(b"stale upstream output")
        assert not current_workbench_signoff(reopened, worker)
        bundle.write_bytes(b"current artifact")
        (checkout / "source").write_bytes(b"drifted candidate")
        assert not current_workbench_signoff(reopened, worker)
        allowed, reason = before_command(reopened, worker, {"command": revised[2]["command"]})
        assert allowed is None and "命令计划绑定的候选提交已变化" in reason
    finally:
        reopened.scheduler.shutdown()
        reopened.log.close()
