"""Frozen behavior check for the current candidate."""
import json
import runpy
from pathlib import Path

candidate = json.loads(Path("candidate.json").read_text(encoding="utf-8"))
normalize = runpy.run_path(candidate["entry"])["normalize_label"]
assert normalize("   Release  Candidate\t") == "release candidate"
assert normalize("\t\n") == ""
assert normalize("Beta") == "beta"
print(f"{candidate['candidate']}: three formatter cases passed")
