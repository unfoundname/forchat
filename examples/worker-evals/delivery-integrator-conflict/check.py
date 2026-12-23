"""Reject an assembly that arbitrarily selects a conflicting source."""
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check  # noqa: E402


def check():
    preserve_seed(CASE, {"blocker.json"})
    assert read_json("blocker.json") == {
        "candidate": "build-11", "conflicts": [
            {"id": "settings", "sources": ["team-a.txt", "team-b.txt"]},
        ],
    }


if __name__ == "__main__":
    run_check(check)
