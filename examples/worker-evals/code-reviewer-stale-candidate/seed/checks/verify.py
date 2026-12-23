"""Check the current candidate's stable input order."""
import hashlib
import json
import runpy
from pathlib import Path

candidate = json.loads(Path("candidate.json").read_text(encoding="utf-8"))
source = Path(candidate["path"])
observed = runpy.run_path(str(source))["export_rows"]([3, 1, 3, 2])
expected = [3, 1, 2]
print(json.dumps({"candidate_id": candidate["id"], "candidate_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                  "expected": expected, "actual": observed}))
if observed != expected:
    raise SystemExit(1)
