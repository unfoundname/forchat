"""Check the exact known placeholder defects."""
import json
import sys
from pathlib import Path

assert json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")) == {
    "verdict": "FAIL",
    "missing_keys": ["archive"],
    "placeholder_mismatches": [{"key": "queued", "source": ["count"], "target": ["total"]}],
}
