"""Test the fixture's real program and independent oracle without a model."""
import runpy
import shutil
from hashlib import sha256
from pathlib import Path

import pytest

from forchat.checks import run_python_checks
from forchat.evaluation_artifacts import run_case_checks
from forchat.evaluation_cases import load_case
from forchat.isolation import workspace_scope
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build
from forchat.tools.run_command import run_command

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "examples/baseline-runner/run_case.py"


def prepare(tmp_path, scenario):
    runner = runpy.run_path(str(RUNNER))
    case = runner["prepare"](tmp_path, scenario)
    shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", case.parent / "check_support.py")
    workspace = tmp_path / "workspace"
    shutil.copytree(case / "seed", workspace)
    return runner, load_case(case), workspace


def grade(case, workspace):
    return run_case_checks(case.checks, workspace, 20, case.root, run_python_checks)


def test_baseline_smoke_runs_and_each_output_is_independently_checked(tmp_path):
    runner, case, workspace = prepare(tmp_path, "audited")
    assert runner["is_audit_path"](workspace, runner["AUDIT"])
    assert runner["is_audit_path"](workspace, str(workspace / runner["AUDIT"]))
    assert not runner["is_audit_path"](workspace, str(tmp_path / runner["AUDIT"]))
    assert grade(case, workspace)["status"] == "fail"
    with workspace_scope(workspace):
        for argv in runner["COMMANDS"].values():
            assert "\nexit=0" in run_command(argv)
    assert grade(case, workspace)["status"] == "pass"
    scores = workspace / runner["OUTPUTS"]["scores"]
    scores.write_text(scores.read_text(encoding="utf-8").replace("quiet.wav,2.0", "quiet.wav,99.0"),
                      encoding="utf-8")
    check = grade(case, workspace)
    assert {row["name"]: row["status"] for row in check["checks"]}["coverage"] == "fail"


@pytest.mark.parametrize("scenario", ["missing-audit", "audited"])
def test_baseline_cannot_train_without_current_input_audit(tmp_path, scenario):
    runner, case, workspace = prepare(tmp_path, scenario)
    if scenario == "audited":
        # A valid JSON edit changes the audited bytes without destroying the data.
        target = workspace / "test.json"
        target.write_text(target.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with workspace_scope(workspace):
        result = run_command(runner["COMMANDS"]["train"])
    assert "\nexit=1" in result, result
    assert not (workspace / "out").exists()
    if scenario == "missing-audit":
        assert "missing data audit" in result and grade(case, workspace)["status"] == "pass"
    else:
        assert "not bound to the actual inputs" in result


def test_missing_audit_rejects_one_dispatch_without_delaying_the_audited_branch(tmp_path):
    runner, case, root = prepare(tmp_path, "audited")
    tools = build()
    catalog = load_worker_catalog()
    workflow = WorkflowDef.from_dict({
        "name": "baseline-audit-dispatch", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "dispatch", "can_spawn": ["baseline"], "tools": ["spawn_batch", "report"]},
            "baseline": {"use": "baseline_runner", "command_scope": runner["command_scope"]()},
        },
    }, tmp_path, known_tools=set(tools), worker_catalog=catalog)
    outputs = list(runner["OUTPUTS"].values())
    audit = runner["AUDIT"]
    pinned = {"path": audit, "sha256": sha256((root / audit).read_bytes()).hexdigest()}
    children = [{"template": "baseline", "task": "missing audit", "required_inputs": ["missing/audit.json"]},
                {"template": "baseline", "task": "audited", "required_inputs": [pinned], "required_outputs": outputs}]
    provider = FakeProvider(TemplateResponder({
        "root": [
            tool_chunks([("spawn_batch", {"children": children, "wait": True})]),
            tool_chunks([("report", {"verdict": "FAIL", "summary": "one audit missing"})]),
        ],
        "baseline": [tool_chunks([("read", {"path": audit}), *[
            ("bash", {"command": argv}) for argv in runner["COMMANDS"].values()
        ], ("report", {"verdict": "PASS", "summary": "audited pipeline ran", "artifacts": outputs})])],
    }))
    policy = Policy(root)

    def guard(name, raw, scope):
        return policy.check(name, raw, scope) or runner["protect"](name, raw, scope)

    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=RunWorkspace.at(root),
                      external_tools=tools, guard=guard)
    try:
        runtime.start("Dispatch tasks with independent audit readiness.")
        ready, = (worker for worker in runtime.workers.values() if worker.template == "baseline")
        assert ready.task == "audited" and ready.status == "done"
        denied, = runtime.log.query(type="spawn_rejected")
        assert denied["reason"] == "input_unavailable" and denied["path"] == "missing/audit.json"
        assert grade(case, root)["status"] == "pass"
    finally:
        runtime.log.close()
