"""Verify fixture provenance and native mounting without a model."""
import json
import runpy
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

from forchat.checks import run_python_checks
from forchat.evaluation_cases import load_case, write_json

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/skill-scout"


@pytest.mark.parametrize(("scenario", "changed", "mounts"), [
    ("ready", False, ["json-input-audit", "local-http-smoke"]),
    ("ready", True, ["local-http-smoke"]),
    ("mixed", False, ["json-input-audit"]),
])
def test_scout_handoff_uses_loaded_skills_and_current_source(tmp_path, monkeypatch, scenario, changed, mounts):
    runner = runpy.run_path(str(EXAMPLE / "run_case.py"))
    path = runner["prepare"](tmp_path, scenario)
    shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", path.parent / "check_support.py")
    case = load_case(path)
    catalog = json.loads((case.seed / "skill-catalog.json").read_text(encoding="utf-8"))
    assert "offline-video-encode" not in catalog
    matrix = {"verdict": "PASS" if scenario == "ready" else "FAIL", "matches": [
        {"requirement": "json-input-audit", "status": "ready", "skill": "json-input-audit",
         "source": catalog["json-input-audit"]["source"], "missing_tools": []},
        {"requirement": "http-readiness", "status": "ready" if scenario == "ready" else "blocked",
         "skill": "local-http-smoke", "source": catalog["local-http-smoke"]["source"],
         "missing_tools": [] if scenario == "ready" else ["run_checks"]},
    ]}
    if scenario == "mixed":
        matrix["matches"].append({"requirement": "offline-video-encode", "status": "missing",
                                  "skill": None, "source": None, "missing_tools": []})
    module = ModuleType("run_case")
    module.ARTIFACT = runner["ARTIFACT"]
    monkeypatch.setitem(sys.modules, "run_case", module)
    replay = runpy.run_path(str(EXAMPLE / "run_handoff.py"))["replay"]
    result = replay(tmp_path / "handoff", case, matrix, changed=changed)
    assert result["verified"] and result["mounted"] == mounts
    artifact = tmp_path / "matrix.json"
    write_json(artifact, matrix)
    check = {"script": str(case.root / "grade.py"), "args": [scenario, str(artifact)]}
    assert run_python_checks([check], case.seed, 10, case.root)["status"] == "pass"
    matrix["matches"][0]["source"] = {**matrix["matches"][0]["source"], "sha256": "0" * 64}
    write_json(artifact, matrix)
    assert run_python_checks([check], case.seed, 10, case.root)["status"] == "fail"
