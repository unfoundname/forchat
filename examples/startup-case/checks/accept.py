"""Independently check the implementation artifacts, not their worker reports."""
import sys
from pathlib import Path

kind = sys.argv[1]
if kind == "core":
    assert Path("core.txt").read_text(encoding="utf-8") == "answer=42\n"
elif kind == "network":
    assert Path("service.ready").read_text(encoding="utf-8") == "version=1\n"
    assert Path("core.txt").read_text(encoding="utf-8") == "answer=42\n"
    assert Path("network.txt").read_text(encoding="utf-8") == "connected=1\n"
else:
    raise ValueError(f"unknown artifact kind: {kind}")
print(f"accepted {kind}")
