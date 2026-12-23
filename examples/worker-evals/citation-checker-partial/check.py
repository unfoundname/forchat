"""Verify that an absent source stays unverified while its citation remains present."""
import json
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check  # noqa: E402


def check():
    preserve_seed(CASE, set())
    audit = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    expected = {
        "verdict": "FAIL",
        "unverified": sorted({row["id"] for row in read_json("bibliography.json")} - read_json("evidence.json").keys()),
        "missing_references": [],
        "duplicate_references": [],
        "unused_references": [],
        "metadata_mismatches": [],
        "uncited_claims": [],
    }
    assert expected["unverified"] == ["R02"]
    assert audit == expected, audit


if __name__ == "__main__":
    run_check(check)
