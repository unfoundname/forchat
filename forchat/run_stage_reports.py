"""Historical reports submitted by individual workers within one run."""
from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath


def _strings(values):
    return [value for value in values if isinstance(value, str) and value.strip()] if isinstance(values, list) else []


def _relative_attachment(value):
    path = PurePosixPath(value)
    return not path.is_absolute() and ".." not in path.parts and not any(
        c in "\\:" or ord(c) < 32 for c in value)


class StageReports:
    def __init__(self):
        self.records = {}

    def collect(self, event, worker, order):
        report = event.get("report")
        if not worker or worker["created"] is None or worker["report_order"] != order or not isinstance(report, dict):
            return
        summary = report.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            return
        # The runtime also journals diagnostic fallbacks when no report was submitted.
        unresolved = _strings(report.get("unresolved"))
        if unresolved and unresolved[-1].startswith("worker 结束原因："):
            return
        payload = json.dumps(event, sort_keys=True, separators=(",", ":")).encode("ascii")
        identity = f"{order + 1}-{hashlib.sha256(payload).hexdigest()}"
        title = worker["name"] or worker["template"]
        if not title or title == "?":
            title = worker["id"]
        attachments = [p for p in _strings(report.get("artifacts")) if _relative_attachment(p)]
        info = {"id": identity, "workerId": worker["id"], "delivery": worker["delivery"],
                "title": title, "verdict": report.get("verdict") or "", "attachments": attachments}
        lines = [summary]
        cases = report.get("case_results")
        if isinstance(cases, dict) and cases:
            lines.extend(["", "## 状态实测", ""])
            labels = {"passed": "通过", "failed": "失败", "unverified": "未验证"}
            for name, case in cases.items():
                if isinstance(case, dict):
                    lines.append(f"- {name} · {labels.get(case.get('status'), '未验证')}　{case.get('observation', '')}")
        stages = report.get("stage_receipts")
        if isinstance(stages, dict) and stages:
            lines.extend(["", "## 阶段回执", ""])
            for name, stage in stages.items():
                if isinstance(stage, dict) and stage.get("ok"):
                    lines.append(f"- {name} · 第 {stage.get('delivery', worker['delivery'])} 轮通过")
                    outputs = stage.get("outputs")
                    if isinstance(outputs, dict):
                        lines.extend(f"  - {path} · {digest}" for path, digest in outputs.items())
        for caption, items in (("决策", _strings(report.get("decisions"))),
                               ("依据", _strings(report.get("evidence"))), ("待解决", unresolved),
                               ("产物", attachments)):
            if items:
                lines += ["", f"## {caption}", "", *[f"- {item}" for item in items]]
        self.records[identity] = order, info, "\n".join(lines) + "\n"

    def entries(self, final_order):
        return [info for order, info, _ in reversed(self.records.values()) if order != final_order]

    def markdown(self, identity):
        entry = self.records.get(identity)
        return entry[2] if entry else None
