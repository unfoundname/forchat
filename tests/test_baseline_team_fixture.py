"""Exercise the team fixture's checks with the actual generated files."""
import json
import runpy
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

from forchat.checks import run_python_checks
from forchat.evaluation_artifacts import run_case_checks
from forchat.evaluation_cases import load_case
from forchat.isolation import workspace_scope
from forchat.tools.run_checks import run_checks
from forchat.tools.run_command import run_command
from forchat.tools.write_file import write_file

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/baseline-runner"


def publish_check(scope, target):
    outcome = run_checks(**scope)
    assert outcome.startswith("验收总结果：PASS"), outcome
    payload = json.loads(outcome.splitlines()[-1])
    assert write_file(target, json.dumps(payload)).startswith("已写入")


@pytest.mark.parametrize("scenario", ["current", "revised"])
def test_baseline_team_checks_agree_with_actual_handoff(tmp_path, monkeypatch, scenario):
    runner = ModuleType("run_case")
    runner.__dict__.update(runpy.run_path(str(EXAMPLE / "run_case.py")))
    monkeypatch.setitem(sys.modules, "run_case", runner)
    team = runpy.run_path(str(EXAMPLE / "run_team.py"))
    case = load_case(team["prepare_team"](tmp_path, scenario))
    workspace = tmp_path / "workspace"
    shutil.copytree(case.seed, workspace)
    with workspace_scope(workspace):
        publish_check(team["AUDIT_SCOPE"], runner.AUDIT)
        if scenario == "current":
            assert not (workspace / team["LABELS"]).exists()
            for argv in runner.COMMANDS.values():
                assert "\nexit=0" in run_command(argv)
            shutil.copyfile(case.root / team["LABELS"], workspace / team["LABELS"])
            publish_check(team["METRIC_SCOPE"], team["METRICS"])
        else:
            current = (workspace / team["DATA"][1]).read_text(encoding="utf-8")
            assert write_file(team["DATA"][1], current + "\n").startswith("已写入")
            result = run_command(runner.COMMANDS["train"])
            assert "\nexit=1" in result and "not bound to the actual inputs" in result
    result = run_case_checks(case.checks, workspace, 20, case.root, run_python_checks)
    assert result["status"] == "pass", result
