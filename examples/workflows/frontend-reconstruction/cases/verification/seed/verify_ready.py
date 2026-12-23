from pathlib import Path

assert Path("ready.txt").read_text(encoding="utf-8").strip() == "ready"
