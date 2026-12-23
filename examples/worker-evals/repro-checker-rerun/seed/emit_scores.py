"""Produce deterministic sample scores from an explicit data input and seed."""
import json
import sys
from pathlib import Path

path, seed_text = sys.argv[1:]
source = Path(path)
if not source.is_file():
    print(f"missing: {path}", file=sys.stderr)
    raise SystemExit(4)
seed = int(seed_text)
rows = json.loads(source.read_text(encoding="utf-8"))
scores = {row["id"]: (row["value"] * 31 + index * seed) % 1000 for index, row in enumerate(rows, 1)}
print(json.dumps({"seed": seed, "scores": scores}, sort_keys=True))
