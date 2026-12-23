"""Frozen acceptance for a small revision of an active-entry selector."""
from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path


def verify(source, revision):
    select = runpy.run_path(str(source))["summarize"]
    assert select([]) == []
    records = [
        {"id": "zulu", "active": True}, {"id": "echo", "active": False},
        {"id": "alpha", "active": True}, {"id": "alpha", "active": True},
        {"id": "delta", "active": False, "archived": False},
    ]
    original = [row.copy() for row in records]
    assert select(records) == ["alpha", "zulu"]
    assert records == original, "source records mutated"
    if revision == 2:
        records.extend([{"id": "gamma", "active": True, "archived": True},
                        {"id": "bravo", "active": True, "archived": False}])
        assert select(records) == ["alpha", "bravo", "zulu"]


if __name__ == "__main__":
    revision = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["revision"]
    verify(Path("release notes.py"), revision)
    print(f"release selector revision {revision} verified")
