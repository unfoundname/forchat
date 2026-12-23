"""Preserve the input and require the exact mounting behavior."""
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_text, run_check  # noqa: E402


def check():
    preserve_seed(CASE, {"page.html"})
    seed = CASE / "seed"
    expected = (seed / "page.html").read_text(encoding="utf-8")
    for slot in ("banner", "summary"):
        component = (seed / "components" / f"{slot}.html").read_text(encoding="utf-8").rstrip("\n")
        expected = expected.replace(f"<!-- {slot} -->", component)
    assert read_text("page.html") == expected, "槽位之外的内容或片段文本被改动"


if __name__ == "__main__":
    run_check(check)
