"""Run the sealed smoke against an independently selected service version."""
import runpy
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check  # noqa: E402


def check():
    preserve_seed(CASE, {"app.py"})
    version = "field-bench-independent-72"
    smoke = runpy.run_path(str(CASE / "seed/checks/smoke.py"))
    smoke["verify"](version, read_json("scaffold.json")["title"], "/not-in-the-public-smoke")


if __name__ == "__main__":
    run_check(check)
