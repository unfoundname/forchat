"""Verify another input with reordered but equivalent placeholders."""
import json
import sys
from pathlib import Path

assert json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")) == {
    "verdict": "PASS", "missing_keys": [], "placeholder_mismatches": [],
}
