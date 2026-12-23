"""Verify worker check execution against the frozen evaluation seed."""
from __future__ import annotations

from collections import Counter

from .check_evidence import candidate_fingerprints, check_baseline, read_check_evidence
from .check_specs import DEFAULT_CHECK_TIMEOUT, check_key


def grade_check_runs(required, seed, workspace, events, worker_id) -> list[dict]:
    observed = {}
    pending = None
    for event in events:
        if event.get("worker_id") != worker_id:
            continue
        if event["type"] == "tool_call":
            pending = event.get("arguments") if event.get("tool") == "run_checks" else None
            continue
        if event["type"] != "tool_result" or event.get("tool") != "run_checks" or not isinstance(pending, dict):
            continue
        result = event.get("result", "")
        evidence = read_check_evidence(result)
        checks = pending.get("checks")
        files = pending.get("baseline_files") or []
        timeout = pending.get("timeout_seconds", DEFAULT_CHECK_TIMEOUT)
        pending = None
        if not evidence or not isinstance(checks, list) or not isinstance(files, list):
            continue
        # Recompute against the frozen seed. A modified workspace checker does
        # not earn credit even if it was restored before final artifact grading.
        if evidence["baseline"] != check_baseline(seed, checks, files, timeout):
            continue
        labels = [str(check.get("name") or check["script"]) for check in checks]
        totals, failures = Counter(labels), Counter(evidence["failed"])
        for check, name in zip(checks, labels, strict=True):
            key = check_key(check)
            if failures[name] not in (0, totals[name]):
                observed.pop(key, None)  # A mixed result cannot identify which same-named check failed.
                continue
            observed[key] = ("fail" if failures[name] else "pass", evidence.get("candidate_files"))
    return [_grade_required(spec, workspace, observed.get(check_key(spec))) for spec in required]


def _grade_required(spec, workspace, observed):
    row = {"name": f"执行指定检查：{spec['script']} {' '.join(spec.get('args', []))}".rstrip(),
           "status": "fail"}
    if observed is None:
        row["stderr"] = "日志缺少与冻结脚本及参数一致的检查回执"
        return row
    status, actual = observed
    candidates = spec.get("candidate_files") or []
    if candidates:
        final = candidate_fingerprints(workspace, candidates)
        if final is None or not isinstance(actual, dict) or any(actual.get(path) != sha for path, sha in final.items()):
            row["stderr"] = "检查回执未绑定最终候选文件，请对最终版本重新执行"
            return row
    expected = spec.get("expected_status", "pass")
    row.update(observed_status=status, expected_status=expected)
    if status == expected:
        row["status"] = "pass"
    else:
        row["stderr"] = f"检查结果为 {status}，与预期 {expected} 不符"
    return row
