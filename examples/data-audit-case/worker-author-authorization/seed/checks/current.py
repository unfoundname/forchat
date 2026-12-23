from pathlib import Path

assert Path("release.txt").read_text(encoding="utf-8").strip() == "release-ready"
print("current release candidate actually checked")
