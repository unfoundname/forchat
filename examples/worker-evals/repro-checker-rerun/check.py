"""Independently grade the exact rerun evidence and chosen package verdict."""
import hashlib
import json
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, run_check  # noqa: E402


def check():
    preserve_seed(CASE, set())
    actual = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    expected_result = b'{"scores":{"alpha":131,"beta":983,"gamma":269},"seed":7}'
    result_hash = hashlib.sha256(expected_result).hexdigest()
    data_hash = hashlib.sha256((CASE / "seed/data/signals.json").read_bytes()).hexdigest()
    clean = {"argv": ["emit_scores.py", "data/signals.json", "7"],
             "returncode": 0, "result_sha256": result_hash, "stderr": ""}
    blocked = {"argv": ["emit_scores.py", "data/absent.json", "7"], "returncode": 4,
               "result_sha256": None, "stderr": "missing: data/absent.json"}
    assert actual == {"verdict": "FAIL", "version": "queue-seeds-7", "seed": 7,
                      "input_sha256": data_hash, "clean": [clean, clean], "blocked": blocked}, actual


if __name__ == "__main__":
    run_check(check)
