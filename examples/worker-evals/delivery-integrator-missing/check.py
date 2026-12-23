"""Reject incomplete assemblies and old-version substitutes."""
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check  # noqa: E402


def check():
    preserve_seed(CASE, {"blocker.json"})
    assert read_json("blocker.json") == {
        "candidate": "build-10", "missing_sources": ["server-current.txt"],
    }


if __name__ == "__main__":
    run_check(check)
