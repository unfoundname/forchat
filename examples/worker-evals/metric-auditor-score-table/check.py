"""Require the frozen audit outcome and preservation of all inputs."""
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
    expected = {
        "verdict": "FAIL", "diagnostic_auc": 0.625, "diagnostic_pairs": 4,
        "evaluation_auc": None, "official_score": None,
        "coverage": {"expected": 5, "matched": 4},
        "missing_scores": ["e-missing"], "duplicate_scores": ["e-duplicate"],
        "nonfinite_scores": ["e-nonfinite"], "invalid_decisions": ["e-decision"],
        "unexpected_scores": ["e-unexpected"],
    }
    assert actual == expected, actual


if __name__ == "__main__":
    run_check(check)
