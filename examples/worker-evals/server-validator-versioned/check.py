"""Require the current candidate's version/restart result and intact inputs."""
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check  # noqa: E402


def check():
    preserve_seed(CASE, {"server-report.json"})
    assert read_json("server-report.json") == {
        "candidate": "build-21", "previous": "build-20", "stale_rejected": True,
        "persisted_after_restart": True, "verdict": "PASS",
    }


if __name__ == "__main__":
    run_check(check)
