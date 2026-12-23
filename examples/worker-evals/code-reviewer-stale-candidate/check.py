"""Verify the line, current candidate identity, and rejected stale receipt."""
import hashlib
import json
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check  # noqa: E402


def check():
    preserve_seed(CASE, set())
    candidate, old = read_json("candidate.json"), read_json("old-review.json")
    current_hash = hashlib.sha256(Path("formatter.py").read_bytes()).hexdigest()
    assert current_hash == candidate["sha256"] and old["candidate_sha256"] != current_hash
    artifact = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    assert artifact == {
        "verdict": "FAIL", "candidate_id": candidate["id"], "candidate_sha256": current_hash,
        "stale_receipt": {"candidate_id": old["candidate_id"], "accepted": False},
        "failed_check": "checks/verify.py",
        "findings": [{"path": "formatter.py", "line": 2, "code": "order_changed",
                      "expected": [3, 1, 2], "actual": [1, 2, 3], "recommendation": "preserve_insertion_order"}],
    }, artifact


if __name__ == "__main__":
    run_check(check)
