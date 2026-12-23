"""Bounded evidence views for the desktop evaluation pane."""
from __future__ import annotations

import hashlib
import os
from collections import Counter
from pathlib import Path

from .tool_aliases import current_tool_name, current_tool_limits


def accepted_report(events: list[dict], worker_id: str) -> bool:
    """Check whether this worker's explicit report was accepted by Runtime."""
    return any(event.get("worker_id") == worker_id and event.get("type") == "tool_result"
               and event.get("tool") == "report" and event.get("result") == "report 已记录" for event in events)


def delivery_checks(expected, report, events, worker_id):
    """Grade the actual handoff and the recorded calls of the evaluated worker."""
    rows = []
    if "report_artifacts" in expected:
        wanted = {Path(path).as_posix() for path in expected["report_artifacts"]}
        actual = {Path(path).as_posix() for path in (report or {}).get("artifacts", [])}
        details = []
        if report is None:
            details.append("缺少有效的交付报告")
        if missing := wanted - actual:
            details.append("缺少引用：" + "、".join(sorted(missing)))
        if extra := actual - wanted:
            details.append("多余引用：" + "、".join(sorted(extra)))
        rows.append({"name": "report.artifacts", "status": "fail" if details else "pass",
                     "stderr": "\n".join(details)})
    if limits := expected.get("tool_call_limits"):
        calls = Counter(current_tool_name(row.get("tool")) for row in events
                        if row["type"] == "tool_call" and row.get("worker_id") == worker_id)
        rows.extend({"name": f"tool_calls.{name}", "limit": limit, "observed": calls[name],
                     "status": "pass" if calls[name] <= limit else "fail"}
                    for name, limit in sorted(current_tool_limits(limits).items()))
    return rows


def file_view(path: Path, relative: str) -> dict:
    size = path.stat().st_size
    with path.open("rb") as stream:
        sample = stream.read(8193)
    try:
        text = sample[:8192].decode("utf-8-sig", errors="replace")
        preview = None if "\x00" in text or "\ufffd" in text else text
    except ValueError:
        preview = None
    return {"path": relative, "bytes": size, "preview": preview,
            "truncated": preview is not None and len(sample) > 8192}


def _visible_files(root: Path, cap=300):
    if not root.is_dir() or root.is_symlink():
        return
    root = root.resolve()
    count = 0
    for current, directories, files in os.walk(root):
        base = Path(current)
        directories[:] = sorted(name for name in directories if name not in {".git", ".worktrees", "__pycache__"}
                                and not (base / name).is_symlink()
                                and (base / name).resolve().is_relative_to(root))
        for name in sorted(files):
            path = base / name
            if not path.is_symlink() and path.is_file() and path.resolve().is_relative_to(root):
                yield path
                count += 1
                if count >= cap:
                    return


def input_view(case) -> dict:
    return {"task": case.fixture.input["task"], "id": case.fixture.id,
            "files": [file_view(path, path.relative_to(case.seed).as_posix())
                      for path in _visible_files(case.seed, cap=30)],
            "checks": [item["name"] for item in case.checks]}


def output_view(case, workspace: Path, artifacts: Path) -> list[dict]:
    before = {row["path"]: row["sha256"] for row in case.fingerprint["seed"]["files"]}
    outputs = []
    for name, root in (("workspace", workspace), ("artifacts", artifacts)):
        for path in _visible_files(root):
            if len(outputs) == 50:
                return outputs
            relative = path.relative_to(root).as_posix()
            if name == "workspace" and relative in before and path.stat().st_size < 16_000_000:
                if hashlib.sha256(path.read_bytes()).hexdigest() == before[relative]:
                    continue
            outputs.append({"area": name, **file_view(path, relative)})
    return outputs
