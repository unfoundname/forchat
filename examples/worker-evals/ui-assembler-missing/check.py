"""Grade the independent, deliberately partial assembly."""
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_text, run_check  # noqa: E402


def check():
    preserve_seed(CASE, {"page.html"})
    seed = CASE / "seed"
    original = (seed / "page.html").read_text(encoding="utf-8")
    banner = (seed / "components/banner.html").read_text(encoding="utf-8").rstrip("\n")
    assert read_text("page.html") == original.replace("<!-- banner -->", banner)


if __name__ == "__main__":
    run_check(check)
