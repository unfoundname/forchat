"""Verify experiment outputs and the independently readable handoff."""
import hashlib
import json
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check, workspace_path  # noqa: E402


def check(scenario, artifact):
    actual = json.loads(Path(artifact).read_text(encoding="utf-8"))
    plan = read_json("experiment-plan.json")
    observed = {name: hashlib.sha256(workspace_path(name).read_bytes()).hexdigest()
                for name in plan["baseline"]["artifact_sha256"]}
    version = plan["baseline"]["version"]
    if scenario == "changed":
        preserve_seed(CASE, set())
        assert observed != plan["baseline"]["artifact_sha256"]
        assert actual == {"verdict": "FAIL", "baseline_version": version, "executed_trials": [],
                          "decision_changes": None, "retain": None, "output_sha256": {}, "blockers": ["stale-baseline"]}
        return
    files = ["trial-control.json", "trial-margin-10.json"]
    preserve_seed(CASE, set(files))
    assert observed == plan["baseline"]["artifact_sha256"]
    assert actual == {
        "verdict": "PASS", "baseline_version": version, "executed_trials": ["control", "margin-10"],
        "decision_changes": 2, "retain": "control",
        "output_sha256": {name: hashlib.sha256(workspace_path(name).read_bytes()).hexdigest() for name in files},
        "blockers": [],
    }, actual
    control, variant = [read_json(name) for name in files]
    assert (control["threshold"], variant["threshold"], control["seed"], variant["seed"]) == (6, 16, 7, 7)
    assert (control["id"], variant["id"]) == ("control", "margin-10")
    for trial, decisions in zip((control, variant), ([0, 0, 1, 1], [0, 0, 0, 0]), strict=True):
        assert trial["rows"] == [{"id": name, "score": score, "decision": decision}
                                 for name, score, decision in zip(
                                     ("quiet.wav", "edge.wav", "transient.wav", "silence.wav"),
                                     (2, 6, 14, 14), decisions, strict=True)]


if __name__ == "__main__":
    run_check(lambda: check(*sys.argv[1:]))
