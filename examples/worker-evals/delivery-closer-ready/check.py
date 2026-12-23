"""Confirm closure uses this candidate's required checks in their original order."""
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check  # noqa: E402


def check():
    preserve_seed(CASE, {"closure.json"})
    assert read_json("closure.json") == {
        "candidate": "build-8", "verdict": "PASS",
        "passed": ["smoke", "compile", "integration"], "failed": [], "missing": [],
    }, "仅用本轮候选的必检项，并按 required 顺序输出"


if __name__ == "__main__":
    run_check(check)
