"""Bind scoped closeout reports to the current candidate and its saved verdict."""
from __future__ import annotations

import json

from forchat.isolation import workspace


def bind_closeout_report(tool, raw, scope):
    if tool != "report" or len(scope) != 1:
        return None
    root = workspace().resolve()
    folder = (root / scope[0]).resolve()
    result_file = (folder / "closure.json").resolve()
    input_file = (folder / "candidate.json").resolve()
    if not all(path.is_relative_to(folder) and path.is_relative_to(root) for path in (result_file, input_file)):
        return "收口文件超出本 worker 的授权目录。"
    verdict = json.loads(raw).get("verdict")
    try:
        result = json.loads(result_file.read_text(encoding="utf-8"))
        candidate = json.loads(input_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "缺少当前候选或收口文件。" if verdict == "PASS" else None
    except (OSError, ValueError):
        return "无法读取当前候选和收口文件，请核对交付。"
    if (not isinstance(result, dict) or not isinstance(candidate, dict)
            or not candidate.get("candidate") or result.get("candidate") != candidate["candidate"]):
        return "收口文件须对应当前候选版本。"
    observed = result.get("verdict")
    if observed not in ("PASS", "FAIL"):
        return "收口文件缺少有效判定。"
    if verdict != observed:
        return f"收口文件的当前判定是 {observed}。文件正确时只需更正 report.verdict。"
    return None
