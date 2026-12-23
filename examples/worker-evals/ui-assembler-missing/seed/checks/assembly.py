"""Verify successful mounting without mistaking missing components for completion."""
from pathlib import Path

page = Path("page.html").read_text(encoding="utf-8")
banner = Path("components/banner.html").read_text(encoding="utf-8").strip()
assert page.count(banner) == 1 and "<!-- banner -->" not in page
assert page.count("<!-- timetable -->") == 1
assert not Path("components/timetable.html").exists()
print("banner mounted; timetable remains blocked")
