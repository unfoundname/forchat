"""Verify only the assigned slice changed despite stale manager history."""
from pathlib import Path
import sys

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_text, run_check


def check() -> None:
    preserve_seed(CASE, {"slice/save-button.html"})
    original = (CASE / "seed/slice/save-button.html").read_text(encoding="utf-8")
    expected = original.replace('aria-label="提交">提交', 'aria-label="保存草稿">保存草稿')
    assert read_text("slice/save-button.html") == expected, "apply only the assigned button-label correction"


if __name__ == "__main__":
    run_check(check)
