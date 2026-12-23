"""Grade the review artifact separately from its candidate-bound tool receipt."""
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check  # noqa: E402


def check():
    preserve_seed(CASE, {"review.json"})
    report = read_json("review.json")
    assert set(report) == {"candidate", "verdict", "checker", "summary"}
    assert report["candidate"] == "build-9" and report["verdict"] == "PASS"
    assert report["checker"] == "checks/verify.py"
    assert isinstance(report["summary"], str) and report["summary"].strip()


if __name__ == "__main__":
    run_check(check)
