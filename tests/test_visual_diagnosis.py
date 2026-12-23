"""A vague or misattributed diagnosis cannot pass the visual critic transfer case."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


CASE = Path(__file__).resolve().parents[1] / "examples/worker-evals/visual-critic-reservations"


@pytest.mark.parametrize("fault", ["vague", "wrong-object", "css-only", "focus", "row-link", "no-retest"])
def test_diagnosis_requires_precise_evidence_and_respects_controls(tmp_path, fault):
    workspace = tmp_path / "workspace"
    shutil.copytree(CASE / "seed", workspace)
    reference = json.loads((CASE / "reference.json").read_text(encoding="utf-8"))
    review = json.loads(reference["artifacts"]["diagnosis.json"])
    action, type_issue = review["issues"]
    if fault == "vague":
        review["issues"] = [{"summary": "排版混乱，应该更好看。"}]
    elif fault == "wrong-object":
        action["expected"] = "R-49"
    elif fault == "css-only":
        type_issue["observed"] = "Fixture Sans"
    elif fault == "focus":
        review["issues"].append({**type_issue, "selector": "#next", "probe": "keyboard_outline"})
    elif fault == "row-link":
        review["issues"].append({**action, "selector": "#row-12"})
    elif fault == "no-retest":
        del type_issue["retest"]
    artifact = tmp_path / "diagnosis.json"
    artifact.write_text(json.dumps(review, ensure_ascii=False), encoding="utf-8")
    result = subprocess.run([sys.executable, "-B", str(CASE / "check.py"), str(artifact)],
                            cwd=workspace, capture_output=True, encoding="utf-8", errors="replace", check=False)
    assert result.returncode == 1
    assert result.stdout.startswith("FAIL:"), result.stderr
