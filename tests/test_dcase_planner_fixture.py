"""Verify that the plan oracle executes current recipes and rejects stale ones."""
import json
import runpy
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

from forchat.check_evidence import candidate_fingerprints
from forchat.checks import run_python_checks
from forchat.evaluation_cases import write_json
from forchat.isolation import workspace_scope
from forchat.tools.run_checks import run_checks
from forchat.tools.run_command import run_command

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/dcase-planner"


def trained_baseline(tmp_path):
    runner = runpy.run_path(str(ROOT / "examples/baseline-runner/run_case.py"))
    source = runner["prepare"](tmp_path / "source", "audited") / "seed"
    with workspace_scope(source):
        for argv in runner["COMMANDS"].values():
            assert "\nexit=0" in run_command(argv)
    files = list(runner["OUTPUTS"].values())
    release = {"version": "synthetic-energy-v1",
               "artifact_sha256": candidate_fingerprints(source, files),
               "input_sha256": candidate_fingerprints(source, ["train.json", "test.json"])}
    return source, release


@pytest.mark.parametrize("scenario", ["current", "stale"])
def test_planner_fixture_executes_only_a_current_approved_plan(tmp_path, scenario):
    source, release = trained_baseline(tmp_path)
    fixture = runpy.run_path(str(ROOT / "examples/dcase-planner/run_case.py"))
    case = fixture["prepare"](tmp_path / "plan-input", scenario, source, release)
    shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", case.parent / "check_support.py")
    workspace = tmp_path / "workspace"
    shutil.copytree(case / "seed", workspace)
    brief = json.loads((workspace / "planning-brief.json").read_text(encoding="utf-8"))
    current = scenario == "current"
    artifact = tmp_path / "plan.json"
    plan = {"verdict": "PASS" if current else "FAIL", "baseline": release,
            "trials": brief["available_trials"] if current else [], "stop": brief["stop"],
            "blockers": [] if current else ["stale-baseline"]}
    write_json(artifact, plan)
    check = {"script": str(case / "grade.py"), "args": [scenario, str(artifact)]}
    result = run_python_checks([check], workspace, 20, case)
    assert result["status"] == "pass", result
    assert not (workspace / "trial-control.json").exists()
    if current:
        assert '"retain": "control"' in result["checks"][0]["stdout"]
        plan["trials"][1]["argv"] = ["python", "-V"]
        write_json(artifact, plan)
        assert run_python_checks([check], workspace, 20, case)["status"] == "fail"
    else:
        with workspace_scope(workspace):
            result = run_command(["python", "trial.py", "control"])
        assert "\nexit=1" in result and "stale-baseline" in result


def load_example(monkeypatch, name):
    module = ModuleType(name)
    module.__dict__.update(runpy.run_path(str(EXAMPLE / f"{name}.py")))
    monkeypatch.setitem(sys.modules, name, module)
    return module


@pytest.mark.parametrize("scenario", ["current", "changed"])
def test_experiment_handoff_keeps_control_and_binds_both_results(tmp_path, monkeypatch, scenario):
    source, release = trained_baseline(tmp_path)
    planner = load_example(monkeypatch, "run_case")
    load_example(monkeypatch, "run_dispatch")
    experiment = load_example(monkeypatch, "run_experiment")
    planned = planner.prepare(tmp_path / "plan-input", "current", source, release)
    brief = json.loads((planned / "seed/planning-brief.json").read_text(encoding="utf-8"))
    plan = {"verdict": "PASS", "baseline": release, "trials": brief["available_trials"],
            "stop": brief["stop"], "blockers": []}
    case = experiment.prepare(tmp_path / "experiment-input", scenario, planner.load_case(planned), plan)
    shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", case.parent / "check_support.py")
    workspace = tmp_path / "workspace"
    shutil.copytree(case / "seed", workspace)
    request = json.loads((workspace / experiment.BRIEF).read_text(encoding="utf-8"))
    with workspace_scope(workspace):
        if scenario == "current":
            for trial in plan["trials"]:
                assert "\nexit=0" in run_command(trial["argv"], timeout_seconds=plan["stop"]["timeout_seconds"])
            output = run_checks(**request["check"])
            assert output.startswith("验收总结果：PASS")
            payload = json.loads(output.splitlines()[-1])
            assert payload["retain"] == "control" and payload["decision_changes"] == 2
        else:
            assert "stale-baseline" in run_command(plan["trials"][0]["argv"])
            payload = request["blocked_report"]
    artifact = tmp_path / "experiment-result.json"
    write_json(artifact, payload)
    check = {"script": str(case / "grade.py"), "args": [scenario, str(artifact)]}
    assert run_python_checks([check], workspace, 10, case)["status"] == "pass"
    if scenario == "current":
        output = workspace / plan["trials"][1]["output"]
        output.write_bytes(output.read_bytes() + b"\n")
        assert run_python_checks([check], workspace, 10, case)["status"] == "fail"
