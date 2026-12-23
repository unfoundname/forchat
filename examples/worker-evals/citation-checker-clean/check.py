"""Reject spurious findings in an independently annotated clean paper."""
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
    reference = json.loads((CASE / "reference.json").read_text(encoding="utf-8"))
    expected = json.loads(reference["artifacts"]["citation-audit.json"])
    assert audit == expected, audit


if __name__ == "__main__":
    run_check(check)
