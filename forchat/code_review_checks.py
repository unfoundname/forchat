"""Deterministic source review shared by the code review extension and background audit."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class ReviewNotice:
    line: int
    rule: str
    detail: str


_PATTERNS = (
    ("possible-secret", re.compile(r"(api[_-]?key|secret|token|password)\s*[:=]\s*['\"][^'\"]{8,}", re.I),
     "possible secret"),
    ("debug-statement", re.compile(r"\b(print|console\.log|pdb\.set_trace|breakpoint)\s*\("),
     "debug statement"),
    ("todo", re.compile(r"\b(TODO|FIXME|XXX)\b"), "TODO/FIXME"),
)


def review_notices(text: str) -> list[ReviewNotice]:
    """Return line locations and rule names without including matched source text."""
    findings = []
    for number, line in enumerate(text.splitlines(), 1):
        for rule, pattern, detail in _PATTERNS:
            if pattern.search(line):
                findings.append(ReviewNotice(number, rule, detail))
        if len(line) > 240:
            findings.append(ReviewNotice(number, "long-line", f"very long line ({len(line)})"))
    return findings
