"""Schema for declarative surfaces contributed to the desktop by plugins."""
from __future__ import annotations

import re


_ID = re.compile(r"[a-z][a-z0-9-]{0,39}\Z")
_FIELDS = {
    "pages": {"id", "title"},
    "sidebar": {"label", "page"},
    "sessions": {"id", "title"},
}


def validate_contributions(value: object) -> None:
    if not isinstance(value, dict) or not value or set(value) - _FIELDS.keys():
        raise ValueError("invalid plugin UI contributions")
    for key, entries in value.items():
        if not isinstance(entries, list) or len(entries) > 16:
            raise ValueError(f"invalid plugin UI {key}")
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != _FIELDS[key]:
                raise ValueError(f"invalid plugin UI {key} item")
            for name, part in entry.items():
                valid = isinstance(part, str) and (
                    bool(_ID.fullmatch(part)) if name in ("id", "page") else 0 < len(part.strip()) <= 80
                )
                if not valid:
                    raise ValueError(f"invalid plugin UI {name}")
        identifier = "page" if key == "sidebar" else "id"
        if len({entry[identifier] for entry in entries}) != len(entries):
            raise ValueError(f"duplicate plugin UI {key} entry")
    pages = {entry["id"] for entry in value.get("pages", [])}
    if any(entry["page"] not in pages for entry in value.get("sidebar", [])):
        raise ValueError("plugin sidebar entry must reference a declared page")
