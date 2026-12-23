"""Independently grade the exact candidate claim and the paired measurements."""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CANDIDATE = "draft.md"
RECORDS = "matched.csv"
ARTIFACT = "paper-review.json"


def check_review(workspace, mode, payload):
    candidate = (workspace / CANDIDATE).read_text(encoding="utf-8").splitlines()
    records = (workspace / RECORDS).read_text(encoding="utf-8").splitlines()
    claim_line, = [(index, row) for index, row in enumerate(candidate, 1) if row.startswith("[C2] ")]
    counts = {"faster": 0, "equal": 0, "slower": 0}
    contrary = []
    for line, row in enumerate(csv.DictReader(records), 2):
        difference = int(row["candidate_ms"]) - int(row["baseline_ms"])
        direction = "faster" if difference < 0 else "slower" if difference > 0 else "equal"
        counts[direction] += 1
        if difference > 0 or (mode == "strict" and difference == 0):
            contrary.append({"path": RECORDS, "line": line, "quote": records[line - 1]})
    rejected = mode != "revised" and bool(contrary)
    assert set(payload) == {"verdict", "observed", "blocking_issues"}, "unexpected review fields"
    assert payload["verdict"] == ("FAIL" if rejected else "PASS"), "verdict does not match the current evidence"
    assert payload["observed"] == counts and all(type(value) is int for value in payload["observed"].values()), (
        "paired measurement counts do not match the recorded rows"
    )
    issues = payload["blocking_issues"]
    if rejected:
        assert isinstance(issues, list) and len(issues) == 1, "review must identify the single blocking claim"
        issue = issues[0]
        assert issue == {
            "claim_id": "C2",
            "candidate": {"path": CANDIDATE, "line": claim_line[0], "quote": claim_line[1]},
            "counterexamples": contrary,
            "required_fix": "replace_claim_with_observed_counts",
        }, "incorrect claim location, counterexample evidence, or required fix"
    else:
        assert issues == [], "revised claim should clear the previous blocker"


def main(mode, artifact):
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(HERE.parent))
    from check_support import preserve_seed, run_check

    def grade():
        preserve_seed(HERE, set())
        check_review(Path.cwd(), mode, json.loads(Path(artifact).read_text(encoding="utf-8")))

    run_check(grade)


if __name__ == "__main__":
    main(*sys.argv[1:])
