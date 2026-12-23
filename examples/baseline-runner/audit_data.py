"""Check the exact inputs and split isolation in the team fixture."""
import hashlib
import json
from pathlib import Path

plan = json.loads(Path("data-plan.json").read_text(encoding="utf-8"))
inputs, split_signals, ids = {}, [], set()
for name, expected in plan["inputs"].items():
    raw = Path(name).read_bytes()
    inputs[name] = hashlib.sha256(raw).hexdigest()
    assert inputs[name] == expected, f"changed input: {name}"
    rows = json.loads(raw)
    assert len(rows) == 4
    signals = set()
    for row in rows:
        assert set(row) == {"id", "samples"} and row["id"] not in ids
        assert len(row["samples"]) == 4 and all(type(value) is int for value in row["samples"])
        ids.add(row["id"])
        signals.add(tuple(row["samples"]))
    split_signals.append(signals)
assert not split_signals[0] & split_signals[1], "duplicate signal across splits"
print(json.dumps({"verdict": "PASS", "inputs": inputs}, sort_keys=True))
