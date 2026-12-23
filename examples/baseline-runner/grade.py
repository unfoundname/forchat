"""Check the calibration, output rows and independently repeat the commands."""
import csv
import hashlib
import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check, workspace_path  # noqa: E402


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def table(path):
    with workspace_path(path).open(encoding="utf-8", newline="") as stream:
        return list(csv.reader(stream))


def rerun(commands, files, *, published_audit=False):
    with TemporaryDirectory(prefix="fixed-baseline-") as folder:
        work = Path(folder) / "workspace"
        shutil.copytree(CASE / "seed", work)
        if published_audit:
            shutil.copyfile(workspace_path("audit.json"), work / "audit.json")
        for argv in commands.values():
            run = subprocess.run([sys.executable, *argv[1:]], cwd=work, capture_output=True,
                                 encoding="utf-8", errors="replace", timeout=10)
            assert run.returncode == 0, run.stderr
        for path in files:
            assert (work / path).read_bytes() == workspace_path(path).read_bytes(), f"clean replay differs: {path}"


def check(mode, *, extra_outputs=(), published_audit=False):
    if mode == "blocked":
        preserve_seed(CASE, set())
        assert not Path("audit.json").exists(), "missing audit may not be fabricated"
        assert not Path("out").exists(), "unaudited input produced a result"
        return
    request = read_json("baseline-request.json")
    outputs = request["outputs"]
    files = list(outputs.values())
    preserve_seed(CASE, set(files) | set(extra_outputs))
    inputs = {path: digest(workspace_path(path)) for path in ("train.json", "test.json")}
    if mode == "calibration":
        assert read_json(outputs["model"]) == {
            "center": 14.0, "threshold": 6.0, "baseline_version": "synthetic-energy-v1",
            "dataset_seed": 7, "training_sha256": inputs["train.json"],
        }
    elif mode == "coverage":
        assert table(outputs["scores"]) == [
            ["filename", "anomaly_score"], ["quiet.wav", "2.0"], ["edge.wav", "6.0"],
            ["transient.wav", "14.0"], ["silence.wav", "14.0"],
        ]
        assert table(outputs["decisions"]) == [
            ["filename", "decision"], ["quiet.wav", "0"], ["edge.wav", "0"],
            ["transient.wav", "1"], ["silence.wav", "1"],
        ]
    else:
        assert mode == "handoff"
        commands = {phase: ["python", "baseline.py", phase, "baseline-request.json"] for phase in ("train", "score")}
        actual = read_json(outputs["handoff"])
        assert actual == {
            "baseline_version": "synthetic-energy-v1", "dataset_seed": 7,
            "environment": {"python": platform.python_version(), "device": "CPU", "dependencies": []},
            "audit": {"path": "audit.json", "sha256": digest(workspace_path("audit.json"))},
            "input_sha256": inputs, "commands": commands,
            "output_sha256": {path: digest(workspace_path(path)) for path in files if path != outputs["handoff"]},
        }
        rerun(commands, files, published_audit=published_audit)


if __name__ == "__main__":
    run_check(lambda: check(sys.argv[1]))
