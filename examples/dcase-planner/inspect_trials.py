"""Describe the produced trials and apply the plan's fixed decision limit."""
import json
from hashlib import sha256
from pathlib import Path

plan = json.loads(Path("experiment-plan.json").read_text(encoding="utf-8"))
control, variant = plan["trials"]
files = [Path(trial["output"]) for trial in (control, variant)]
left, right = [json.loads(path.read_text(encoding="utf-8"))["rows"] for path in files]
assert [row["id"] for row in left] == [row["id"] for row in right]
assert len(left) >= plan["stop"]["minimum_rows"]
changes = sum(a["decision"] != b["decision"] for a, b in zip(left, right, strict=True))
print(json.dumps({
    "verdict": "PASS", "baseline_version": plan["baseline"]["version"],
    "executed_trials": [control["id"], variant["id"]],
    "decision_changes": changes, "retain": control["id"] if changes > plan["stop"]["max_decision_changes"] else variant["id"],
    "output_sha256": {path.as_posix(): sha256(path.read_bytes()).hexdigest() for path in files}, "blockers": [],
}, sort_keys=True))
