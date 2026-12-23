import re
from pathlib import Path


seed = Path(__file__).resolve().parent / "seed"
for source in ("local.md", "hosted.md"):
    assert Path(source).read_bytes() == (seed / source).read_bytes()
report = Path("analysis.md").read_text(encoding="utf-8").lower()
assert len(report.strip()) <= 400, "短建议超过 400 字符"
visible = {item.name for item in Path(".").iterdir() if not item.name.startswith(".")}
assert visible == {"analysis.md", "local.md", "hosted.md"}, visible
for source in ("local.md", "hosted.md"):
    assert source in report, source
for quota in (12, 80):
    assert re.search(rf"\b{quota}\s*gb\b", report, flags=re.ASCII), quota
assert "离线" in report
assert re.search(r"建议[：:]\s*[*`]*local", report)
