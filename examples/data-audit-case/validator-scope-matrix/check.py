"""Verify the immutable input and exact validator classification."""
import json
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
WORKSPACE = Path.cwd()
seed = CASE / "seed"
known = {item.relative_to(seed) for item in seed.rglob("*") if item.is_file()}
assert {item.relative_to(WORKSPACE) for item in WORKSPACE.rglob("*") if item.is_file()} == known
for relative in known:
    assert relative.read_bytes() == (seed / relative).read_bytes(), relative
reference = json.loads((CASE / "reference.json").read_text(encoding="utf-8"))
actual = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
assert actual == json.loads(reference["artifacts"]["validation-audit.json"]), actual
print("validator artifact verified")
