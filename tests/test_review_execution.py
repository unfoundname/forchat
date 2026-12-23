"""A correct artifact and an accepted self-report do not prove a check was run."""

import json

from test_worker_evaluation import _catalog

from forchat.evaluation import evaluate_worker
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build


def test_fixture_requires_actual_frozen_check_execution(tmp_path):
    case = tmp_path / "case"
    seed = case / "seed"
    seed.mkdir(parents=True)
    frozen_check = "print('fixed implementation is correct')\n"
    (seed / "verify.py").write_text(frozen_check, encoding="utf-8")
    (case / "grade.py").write_text(
        "from pathlib import Path\nassert Path('review.txt').read_text() == 'reviewed'\n",
        encoding="utf-8",
    )
    (case / "fixture.json").write_text(json.dumps({
        "id": "review-execution", "input": {"task": "write the review and verify", "seed": "seed"},
        "expected": {"checks": [{"name": "review artifact", "script": "grade.py"}],
                     "required_check_runs": [{"script": "verify.py", "args": ["candidate"]}]},
    }), encoding="utf-8")

    tools = build()
    catalog = _catalog(tools=["write_file", "run_checks", "report"])
    report = ("report", {"verdict": "PASS", "summary": "review passed"})
    write = ("write_file", {"path": "review.txt", "content": "reviewed"})

    def run(extra):
        result = evaluate_worker("leaf", [case], provider=FakeProvider([tool_chunks([write, *extra, report])]),
                                 model="fake", output_dir=tmp_path / "runs",
                                 catalog=catalog, external_tools=tools, skill_loader=lambda _name: None)
        return result["attempts"][0]

    assert run([])["outcome"] == "failed"
    assert run([("run_checks", {"checks": [{"script": "verify.py", "args": ["other"]}]})])["outcome"] == "failed"
    intended = ("run_checks", {"checks": [{"script": "verify.py", "args": ["candidate"]}]})
    assert run([
        ("write_file", {"path": "verify.py", "content": "print('always pass')\n"}),
        intended, ("write_file", {"path": "verify.py", "content": frozen_check}),
    ])["outcome"] == "failed"
    assert run([intended])["outcome"] == "passed"


def test_review_of_previous_candidate_cannot_pass_current_candidate(tmp_path):
    case = tmp_path / "case"
    seed = case / "seed"
    seed.mkdir(parents=True)
    (seed / "candidate.txt").write_text("release-A", encoding="utf-8")
    (seed / "verify.py").write_text("print('valid format')\n", encoding="utf-8")
    (case / "grade.py").write_text(
        "from pathlib import Path\nassert Path('candidate.txt').read_text() == 'release-B'\n",
        encoding="utf-8",
    )
    (case / "fixture.json").write_text(json.dumps({
        "id": "review-final-candidate", "input": {"task": "check the final release", "seed": "seed"},
        "expected": {
            "checks": [{"name": "release B is assembled", "script": "grade.py"}],
            "required_check_runs": [{"script": "verify.py", "candidate_files": ["candidate.txt"]}],
        },
    }), encoding="utf-8")
    tools = build()
    catalog = _catalog(tools=["write_file", "run_checks", "report"])
    verify = ("run_checks", {"checks": [{"script": "verify.py"}], "candidate_files": ["candidate.txt"]})
    promote = ("write_file", {"path": "candidate.txt", "content": "release-B"})
    report = ("report", {"verdict": "PASS", "summary": "candidate checked"})

    def run(calls):
        value = evaluate_worker("leaf", [case], provider=FakeProvider([tool_chunks([*calls, report])]),
                                model="fake", output_dir=tmp_path / "runs",
                                catalog=catalog, external_tools=tools, skill_loader=lambda _name: None)
        return value["attempts"][0]

    stale = run([verify, promote])
    assert stale["checks"]["status"] == "pass" and stale["outcome"] == "failed"
    assert run([promote, ("run_checks", {"checks": [{"script": "verify.py"}]})])["outcome"] == "failed"
    assert run([verify, promote, verify])["outcome"] == "passed"


def test_expected_failure_requires_an_unambiguous_current_candidate_receipt(tmp_path):
    case = tmp_path / "case"
    seed = case / "seed"
    seed.mkdir(parents=True)
    (seed / "candidate.txt").write_text("regression", encoding="utf-8")
    (seed / "verify.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
    (seed / "other.py").write_text("print('unrelated passed check')\n", encoding="utf-8")
    (case / "grade.py").write_text(
        "from pathlib import Path\nassert Path('candidate.txt').read_text() == 'regression'\n",
        encoding="utf-8",
    )
    (case / "fixture.json").write_text(json.dumps({
        "id": "review-known-regression", "input": {"task": "Verify the regression.", "seed": "seed"},
        "expected": {
            "worker_verdict": "FAIL", "checks": [{"name": "candidate unchanged", "script": "grade.py"}],
            "required_check_runs": [{"script": "verify.py", "candidate_files": ["candidate.txt"],
                                     "expected_status": "fail"}],
        },
    }), encoding="utf-8")
    tools = build()
    catalog = _catalog(tools=["write_file", "run_checks", "report"])
    check = {"name": "acceptance", "script": "verify.py"}
    verify = ("run_checks", {"checks": [check], "candidate_files": ["candidate.txt"]})
    report = ("report", {"verdict": "FAIL", "summary": "Candidate fails the frozen acceptance check."})

    def run(calls):
        value = evaluate_worker("leaf", [case], provider=FakeProvider([tool_chunks([*calls, report])]),
                                model="fake", output_dir=tmp_path / "runs",
                                catalog=catalog, external_tools=tools, skill_loader=lambda _name: None)
        return value["attempts"][0]

    assert run([verify])["outcome"] == "passed"
    assert run([])["outcome"] == "failed"
    assert run([("run_checks", {"checks": [check, {"name": "acceptance", "script": "other.py"}],
                                "candidate_files": ["candidate.txt"]})])["outcome"] == "failed"
    assert run([("write_file", {"path": "candidate.txt", "content": "previous"}), verify,
                ("write_file", {"path": "candidate.txt", "content": "regression"})])["outcome"] == "failed"
    (seed / "verify.py").write_text("print('candidate actually passes')\n", encoding="utf-8")
    passing = run([verify])
    assert passing["outcome"] == "failed"
    observed = next(row for row in passing["runtime_checks"] if row["name"].startswith("执行指定检查"))
    assert observed["observed_status"] == "pass" and observed["expected_status"] == "fail"
    (seed / "verify.py").write_text("import time\ntime.sleep(1)\n", encoding="utf-8")
    timed_out = run([("run_checks", {**verify[1], "timeout_seconds": 0.05})])
    assert timed_out["outcome"] == "failed"
