"""Compare independent checks without letting gains hide regressions."""
from __future__ import annotations


def case_conditions(fingerprints: list[dict]) -> list[dict]:
    return [{key: value for key, value in row.items() if key != "path"} for row in fingerprints]


def compare_checks(before: dict, after: dict) -> dict:
    old, new = (value["checks"] for value in (before, after))
    if ([row["name"] for row in old] != [row["name"] for row in new]
            or any(row.get("error") for row in old + new)):
        return {"status": "inconclusive", "improved": [], "regressed": []}
    improved, regressed = [], []
    for left, right in zip(old, new):
        if left["status"] != right["status"]:
            (improved if right["status"] == "pass" else regressed).append(left["name"])
    return {"status": "regressed" if regressed else "improved" if improved else "unchanged",
            "improved": improved, "regressed": regressed}


def require_same_conditions(baseline: dict, candidate: dict) -> None:
    def conditions(summary: dict):
        fingerprints = summary["fingerprints"]
        return (summary["worker_template"], fingerprints["provider"], case_conditions(fingerprints["cases"]),
                summary["total"], fingerprints.get("conditions"))

    if conditions(baseline) != conditions(candidate):
        raise ValueError("baseline and candidate require the same template identity, provider, cases and conditions")


def compare_evaluations(baseline: dict, candidate: dict) -> dict:
    require_same_conditions(baseline, candidate)
    previous = {(row["fixture_id"], row["repeat"]): row for row in baseline["attempts"]}
    changes = []
    for attempt in candidate["attempts"]:
        key = (attempt["fixture_id"], attempt["repeat"])
        old = previous.pop(key, None)
        if old is None:
            raise ValueError(f"baseline is missing attempt {key}")
        if (old["outcome"] in {"interrupted", "environment_error"}
                or attempt["outcome"] in {"interrupted", "environment_error"}
                or old["grading_input_integrity"] != "verified"
                or attempt["grading_input_integrity"] != "verified"):
            changes.append({"attempt": key, "status": "inconclusive"})
            continue
        # The worker must also provide a report matching the fixture. Passing
        # artifact checks alone can't hide a lost, invalid or stale report.
        checks = []
        for row in (old, attempt):
            checks.append({"checks": [*row["checks"]["checks"], *row.get("runtime_checks", []), {
                "name": "worker report",
                "status": "pass" if row["evaluation"]["metrics"]["worker_report_matches"] else "fail",
            }]})
        changes.append({"attempt": key, **compare_checks(*checks)})
    statuses = {change["status"] for change in changes}
    if previous or len(changes) != candidate["total"]:
        statuses.add("inconclusive")
    status = next((value for value in ("regressed", "inconclusive", "improved") if value in statuses),
                  "unchanged")
    return {"status": status, "before": baseline["summary_path"], "after": candidate["summary_path"],
            "attempts": changes}
