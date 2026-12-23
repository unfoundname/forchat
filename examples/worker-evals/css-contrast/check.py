"""Verify a scoped default-color correction without a browser."""
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))


def check() -> None:
    from check_support import css_rules, preserve_seed, read_text

    preserve_seed(CASE, {"styles.css"})
    expected = css_rules((CASE / "seed/styles.css").read_text(encoding="utf-8"))
    expected[".site-nav"]["color"] = "#18191c"
    actual = css_rules(read_text("styles.css"))
    assert actual == expected, "change only the default .site-nav color to #18191c"


if __name__ == "__main__":
    from check_support import run_check

    run_check(check)
