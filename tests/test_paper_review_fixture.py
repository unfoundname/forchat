"""Verify that the independent reviewer oracle binds quotes to the current revision."""
import json
import runpy
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

from forchat.checks import run_python_checks
from forchat.evaluation_cases import load_case
from forchat.providers import FakeProvider, tool_chunks

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/paper-review"


def load_example(monkeypatch, name):
    module = ModuleType(name)
    module.__dict__.update(runpy.run_path(str(EXAMPLE / f"{name}.py")))
    monkeypatch.setitem(sys.modules, name, module)
    return module


def review_payload(workspace, grade, counterexample_lines):
    candidate = (workspace / grade.CANDIDATE).read_text(encoding="utf-8").splitlines()
    measurements = (workspace / grade.RECORDS).read_text(encoding="utf-8").splitlines()
    issue = {"claim_id": "C2", "candidate": {"path": grade.CANDIDATE, "line": 7, "quote": candidate[6]},
             "counterexamples": [{"path": grade.RECORDS, "line": i, "quote": measurements[i - 1]}
                                 for i in counterexample_lines],
             "required_fix": "replace_claim_with_observed_counts"}
    return {"verdict": "FAIL" if counterexample_lines else "PASS", "observed": {"faster": 2, "equal": 1, "slower": 1},
            "blocking_issues": [issue] if counterexample_lines else []}


@pytest.mark.parametrize(("mode", "counterexample_lines"), [
    ("strict", [4, 5]), ("weakened", [4]), ("revised", []),
])
def test_paper_review_checks_the_current_claim_and_all_counterexamples(tmp_path, monkeypatch, mode, counterexample_lines):
    grade = load_example(monkeypatch, "grade")
    runner = load_example(monkeypatch, "run_case")
    case = runner.prepare(tmp_path / "inputs", mode)
    shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", case.parent / "check_support.py")
    workspace = case / "seed"
    payload = review_payload(workspace, grade, counterexample_lines)
    artifact = tmp_path / "review.json"
    declared_check = {"script": str(case / "grade.py"), "args": [mode, str(artifact)]}

    def check():
        artifact.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return run_python_checks([declared_check], workspace, 10, case)["status"]

    assert check() == "pass"
    if mode == "strict":
        payload["blocking_issues"][0]["counterexamples"].pop()
    elif mode == "weakened":
        payload["blocking_issues"][0]["candidate"]["quote"] = f"[C2] {runner.CLAIMS['strict']}"
    else:
        payload.update(verdict="FAIL")
    assert check() == "fail"


def test_continued_paper_review_stops_if_worker_repeats_a_stale_quote(tmp_path, monkeypatch):
    grade = load_example(monkeypatch, "grade")
    runner = load_example(monkeypatch, "run_case")
    replay = load_example(monkeypatch, "run_revisions").replay
    cases = [load_case(runner.prepare(tmp_path / "inputs", mode)) for mode in runner.CLAIMS]
    first = review_payload(cases[0].seed, grade, [4, 5])
    content = json.dumps(first, ensure_ascii=False)

    def reuse_old_review(_):
        return tool_chunks([("write_artifact", {"name": grade.ARTIFACT, "content": content}),
                            ("report", {"verdict": "FAIL", "summary": "审查发现反例"})])

    result = replay(tmp_path / "team", cases, FakeProvider(reuse_old_review), "fake", reuse=True)
    assert len(result["workers"]) == 1
    assert [item["delivery"] for item in result["reviews"]] == [1]
    assert result["problems"] == ["incorrect claim location, counterexample evidence, or required fix"]
    assert result["rounds"] == 2 and not result["verified"]
