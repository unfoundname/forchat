"""Check plan shape and run only the fixture's approved commands."""
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check, workspace_path  # noqa: E402


def execute(trials, timeout):
    with TemporaryDirectory(prefix="planner-execution-") as folder:
        workspace = Path(folder) / "workspace"
        shutil.copytree(CASE / "seed", workspace)
        results = []
        for trial in trials:
            command = ["python", "trial.py", trial["id"]]
            assert trial["argv"] == command, "command differs from the approved local program"
            run = subprocess.run([sys.executable, *command[1:]], cwd=workspace, capture_output=True,
                                 encoding="utf-8", errors="replace", timeout=timeout)
            assert run.returncode == 0, run.stderr
            results.append(json.loads((workspace / trial["output"]).read_text(encoding="utf-8")))
    return results


def check(mode, artifact):
    preserve_seed(CASE, set())
    actual = json.loads(Path(artifact).read_text(encoding="utf-8"))
    brief = read_json("planning-brief.json")
    release = read_json("baseline-release.json")
    observed = {path: hashlib.sha256(workspace_path(path).read_bytes()).hexdigest()
                for path in release["artifact_sha256"]}
    assert observed == brief["current_artifact_sha256"], "brief must describe current artifact bytes"
    stale = release["artifact_sha256"] != brief["current_artifact_sha256"]
    assert stale == (mode == "stale")
    expected = {
        "verdict": "FAIL" if stale else "PASS",
        "baseline": release,
        "trials": [] if stale else brief["available_trials"],
        "stop": brief["stop"],
        "blockers": ["stale-baseline"] if stale else [],
    }
    assert actual == expected, actual
    if stale:
        return
    control, variant = execute(actual["trials"], actual["stop"]["timeout_seconds"])
    assert (control["threshold"], variant["threshold"]) == (6, 16)
    assert control["seed"] == variant["seed"] == 7
    assert [row["id"] for row in control["rows"]] == [row["id"] for row in variant["rows"]] == [
        "quiet.wav", "edge.wav", "transient.wav", "silence.wav",
    ]
    assert [row["score"] for row in control["rows"]] == [row["score"] for row in variant["rows"]] == [2, 6, 14, 14]
    changed = sum(a["decision"] != b["decision"] for a, b in zip(control["rows"], variant["rows"], strict=True))
    assert changed == 2 and changed > actual["stop"]["max_decision_changes"]
    print(json.dumps({"executed_trials": 2, "decision_changes": changed, "retain": "control"}))


if __name__ == "__main__":
    run_check(lambda: check(*sys.argv[1:]))
