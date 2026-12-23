"""Check the exact closure against the fixed conflict oracle."""
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import check_reference_outputs, run_check  # noqa: E402


if __name__ == "__main__":
    run_check(lambda: check_reference_outputs(CASE))
