"""Verify a single transaction survives a fresh module load."""
import runpy
import tempfile
from pathlib import Path

with tempfile.TemporaryDirectory(dir=Path.cwd()) as temporary:
    db = str(Path(temporary) / "data.sqlite")
    key = runpy.run_path("storage.py")["add"](db, "  样例  ")
    assert type(key) is int and key > 0
    assert runpy.run_path("storage.py")["get"](db, key) == "  样例  "
print("persistence smoke passed")
