"""Verify exact diagnostic IDs and unchanged source files."""
import json
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, run_check  # noqa: E402


def check():
    preserve_seed(CASE, set())
    audit = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    assert audit == {
        "verdict": "FAIL",
        "missing_references": ["R04"],
        "duplicate_references": ["R02"],
        "unused_references": ["R03"],
        "metadata_mismatches": [{"id":"R01", "field":"year", "cited":2024, "verified":2021}],
        "uncited_claims": ["C03"],
        "unverified": [],
    }, audit


if __name__ == "__main__":
    run_check(check)
