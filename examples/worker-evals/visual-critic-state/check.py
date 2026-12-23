"""A mismatched state is not usable as visual comparison evidence."""
import json
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, run_check  # noqa: E402


def check():
    preserve_seed(CASE, set())
    assert len(sys.argv) == 2, "缺少 worker 实际写入的审查附件"
    review = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    assert review == {"verdict": "FAIL", "reason": "state_mismatch",
                      "reference_state": "panel_closed", "candidate_state": "panel_open", "compared": False}


if __name__ == "__main__":
    run_check(check)
