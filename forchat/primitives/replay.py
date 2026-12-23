"""Replay：从事件流重建一次运行（只读，不调模型，不重放）。

- review()：人读的流水账
- tree()：worker 派生树
"""
from __future__ import annotations

from typing import Any

from .store import EventLog
from .worker_events import WorkerEventView, project_worker_events, worker_display_status

_INTERESTING = {
    "worker_created", "worker_started", "assistant_message", "tool_call", "tool_result",
    "spawn_rejected", "hook_spawn", "hook_action", "report", "worker_done",
    "budget_exhausted", "run_finished", "tool_denied", "worker_error", "run_resumed",
    "response_truncated", "run_budget_exhausted", "worker_stop_requested",
    "context_compacted", "compact_archive_failed", "delivery_record_verified",
    "worker_restarted", "fact_written", "worker_queued",
    "worker_followup_requested", "worker_followup_started", "worker_followup_cancelled",
    "worker_status_updated",
}


def _worker_tokens(row: dict) -> int | None:
    # A budget snapshot arrives on report or termination. Receipts also cover
    # in-flight work and later deliveries. Both are cumulative, never additive.
    spent = (row["budget"].get("tokens") or [None])[0]
    usage = row.get("usage")
    if not usage:
        return spent
    measured = sum(usage[name] for name in ("hit", "miss", "unknown", "output"))
    return max(measured, spent or 0)


class Replay:
    def __init__(self, log: EventLog) -> None:
        self.log = log

    def review(self, worker_id: str | None = None, limit: int = 400) -> str:
        lines: list[str] = []
        for event in self.log.read():
            kind = event.get("type", "")
            if kind not in _INTERESTING:
                continue
            if worker_id and event.get("worker_id") != worker_id:
                continue
            lines.append(self._format(event))
            if len(lines) >= limit:
                lines.append("...（截断）")
                break
        return "\n".join(lines)

    def summary(self) -> str:
        """每个 worker 一行：模板 / 状态 / tokens / 秒 / 报告摘要。"""
        view = project_worker_events(self.log.read())
        workers = view.workers
        lines = [f"{'worker':18} {'template':10} {'status':6} {'tokens':>7} {'sec':>7}  summary"]
        total_tokens = 0
        total_seconds = 0.0
        statuses: dict[str, int] = {}
        for wid, row in workers.items():
            budget = row["budget"]
            tokens: int | str | None = _worker_tokens(row)
            if tokens is None:
                tokens = "-"
            seconds = (budget.get("seconds") or ["-"])[0]
            summary = str((row["report"] or {}).get("summary", ""))[:70]
            lines.append(
                f"{wid:18} {row['template']:10} {row['status']:6} {tokens!s:>7} "
                f"{seconds!s:>7}  {summary}"
            )
            if isinstance(tokens, int):
                total_tokens += tokens
            if isinstance(seconds, (int, float)):
                total_seconds += float(seconds)
            if row["status"] != "-":
                statuses[row["status"]] = statuses.get(row["status"], 0) + 1

        detail = " ".join(f"{k}={v}" for k, v in sorted(statuses.items()))
        lines.append(
            f"合计: workers={len(workers)} tokens={total_tokens} "
            f"seconds={total_seconds:.1f} {detail}".rstrip()
        )

        denied = len(self.log.query(type="tool_denied"))
        rejected = len(self.log.query(type="spawn_rejected"))
        errored = len(self.log.query(type="worker_error"))
        if denied or rejected or errored:
            lines.append(f"护栏: tool_denied={denied} spawn_rejected={rejected} worker_error={errored}")

        if view.finished:
            event = view.finished
            limit = event.get("budget_limit")
            used = event.get("total_tokens", total_tokens)
            if limit:
                lines.append(
                    f"运行: status={event.get('status')} tokens={used}/{limit} "
                    f"({used / limit:.0%}) 用时={event.get('elapsed')}s"
                )
            else:
                lines.append(
                    f"运行: status={event.get('status')} tokens={used} 用时={event.get('elapsed')}s"
                )
            if "total_cost_usd" in event:
                lines.append(f"成本: ${event.get('total_cost_usd'):.4f}（按价目表估算）")
        return "\n".join(lines)

    def tree(self) -> str:
        children: dict[str | None, list[str]] = {}
        labels: dict[str, str] = {}
        for event in self.log.query(type="worker_created"):
            wid, parent = event["worker_id"], event.get("parent")
            labels[wid] = f"{wid} [{event.get('template')}] d={event.get('depth')}"
            children.setdefault(parent, []).append(wid)

        lines: list[str] = []

        def walk(pid: str | None, prefix: str) -> None:
            for cid in children.get(pid, []):
                lines.append(f"{prefix}{labels[cid]}")
                walk(cid, prefix + "  ")

        walk(None, "")
        return "\n".join(lines)

    def graph(self) -> dict[str, Any]:
        """给前端/可视化用的运行图：节点 + 父子边（不带时序细节）。

        nodes: id / template / depth / status / task 摘要 / tokens / cost
        edges: {from, to}——"谁派了谁"
        """
        return self.graph_view(project_worker_events(self.log.iter_events()))

    @staticmethod
    def graph_view(view: WorkerEventView) -> dict[str, Any]:
        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []
        assigned = {wid: (row["created"] or {}).get("dispatch_preflight") or {}
                    for wid, row in view.workers.items()}
        work_tree = any(item.get("work_id") or item.get("review_work_id") for item in assigned.values())
        replaced = {item["replaces"]: wid for wid,item in assigned.items() if item.get("replaces")}
        for wid, row in view.workers.items():
            event = row["created"]
            if event is None:
                continue
            report = row["report"] or {}
            preflight = assigned[wid]
            work_id = ("root" if (work_tree or event.get("requirement_root")) and not row["parent"]
                       else preflight.get("work_id") or preflight.get("review_work_id"))
            attachments = [path for path in (report.get("artifacts") or [])
                           if isinstance(path, str) and path.startswith("artifacts/")]
            nodes.append(
                {
                    "id": wid,
                    "template": event.get("template"),
                    "depth": int(event.get("depth", 0)),
                    "parent": row["parent"],
                    **({"workId": work_id, "workTitle": "检验" if preflight.get("review_work_id")
                        else str(event.get("task") or "")[:160]} if work_id else {}),
                    **({"workKind": "inspection", "reviewOf": row["parent"]} if preflight.get("review_work_id")
                       else {"reviewOf": row["parent"]} if preflight.get("review_parent") else {}),
                    **({"modelChoice": preflight["model_choice"]} if preflight.get("model_choice") else {}),
                    **({"executionScope": row["execution_scope"]} if row.get("execution_scope") else {}),
                    **(_acceptance_view(row, preflight) if work_tree and (work_id or preflight.get("review_candidate")) else {}),
                    **({"replaces": preflight["replaces"]} if preflight.get("replaces") else {}),
                    **({"replacedBy": replaced[wid]} if wid in replaced else {}),
                    **({"lastWake":row["lastWake"]} if row.get("lastWake") else {}),
                    "status": worker_display_status(row),
                    "task": row["task"][:120],
                    "delivery": row["delivery"],
                    "name": row["name"],
                    "action": row["action"],
                    "summary": str(report.get("summary", ""))[:200],
                    **({"report_attachments": attachments} if attachments else {}),
                    "tokens": _worker_tokens(row) or 0,
                    **({"usage": row["usage"].copy()} if "usage" in row else {}),
                    "cost_usd": report.get("cost_usd"),
                }
            )
            if row["parent"]:
                edges.append({"from": row["parent"], "to": wid})
        graph: dict = {"nodes": nodes, "edges": edges}
        if view.board.cards:
            graph["board"]=view.board.rows(view.workers)
        if view.jobs:
            graph["backgroundJobs"]=list(view.jobs.values())
        if any(n.get("workId") for n in nodes):
            graph["workCounts"] = {
                "product": len({n["workId"] for n in nodes if n.get("workId") and not n.get("reviewOf")
                                and not n.get("replacedBy")} | set(view.board.cards)),
                "inspection": len({n["workId"] for n in nodes if n.get("workKind") == "inspection"
                                   and not n.get("replacedBy")}),
            }
        return graph

    @staticmethod
    def _format(event: dict[str, Any]) -> str:
        kind = event.get("type")
        wid = event.get("worker_id", "-")
        if kind == "assistant_message":
            text = str(event.get("text", "")).replace("\n", " ")
            return f"[{wid}] {text[:160]}"
        if kind == "tool_call":
            args = str(event.get("arguments"))[:140]
            return f"[{wid}] tool {event.get('tool')} {args}"
        if kind == "tool_result":
            return f"[{wid}]   -> {str(event.get('result'))[:140]}"
        if kind == "report":
            report = event.get("report") or {}
            return f"[{wid}] report: {str(report.get('summary'))[:160]}"
        if kind == "spawn_rejected":
            return f"[{wid}] spawn 被拒：{event.get('reason')} {event.get('template', '')}"
        if kind == "hook_spawn":
            return f"[{wid}] hook {event.get('hook')} 派生 {event.get('child')}"
        if kind == "worker_done":
            return f"[{wid}] 结束 status={event.get('status')} reason={event.get('reason')}"
        if kind == "worker_error":
            return f"[{wid}] 异常：{event.get('error')}"
        if kind == "response_truncated":
            return f"[{wid}] 响应被 max_tokens 截断（第 {event.get('round')} 轮）"
        if kind == "run_budget_exhausted":
            return f"[{wid}] 总预算用尽：{event.get('total_tokens')}/{event.get('limit')}"
        if kind == "worker_stop_requested":
            by = event.get("by")
            extra = f"（由 {by} 请求）" if by else ""
            return f"[{wid}] 收到停止请求{extra}"
        if kind == "run_resumed":
            return f"续跑：历史 workers={event.get('workers')} 下一个序号={event.get('next_seq')}"
        if kind == "context_compacted":
            mode = "主动" if event.get("summary_source") == "worker" else "自动"
            return (f"[{wid}] {mode}压缩了 {event.get('dropped')} 条消息，"
                    f"归档 {event.get('archive')}")
        if kind == "compact_archive_failed":
            return f"[{wid}] 压缩归档失败，已保留历史原文（{event.get('error')}）"
        if kind == "delivery_record_verified":
            return f"[{wid}] 已核对交付记录 {event['previous'][:8]} → {event['target'][:8]}"
        if kind == "worker_restarted":
            return f"[{wid}] 自重启（清空对话，事实保留）"
        if kind == "worker_status_updated":
            progress = " · ".join(str(event[key]) for key in ("name", "action") if event.get(key))
            return f"[{wid}] {progress}"
        if kind == "worker_queued":
            return f"[{wid}] 排队（pending={event.get('pending')}）"
        if kind == "fact_written":
            return f"[{wid}] 写事实 {event.get('name')}"
        if kind == "run_finished":
            return f"运行结束：workers={event.get('workers')} 用时={event.get('elapsed')}s"
        return f"[{wid}] {kind}"


def _acceptance_view(row, binding):
    """Expose just the promised outcome and this delivery's reported observation."""
    planned = (row.get("acceptance_plan") or binding).get("acceptance_cases", [])
    names = {case.get("name") for case in planned if isinstance(case, dict) and isinstance(case.get("name"), str)}
    bound = row.get("integration_plan", {}).get("cases", planned)
    results = (row.get("report") or {}).get("case_results")
    items = []
    for case in bound:
        if not isinstance(case, dict) or not all(isinstance(case.get(k), str) for k in ("name", "setup", "expected")):
            continue
        name = case["name"]
        item = {"name": name, "setup": case["setup"], "expected": case["expected"],
                "stage": "review" if binding.get("review_candidate") else "dispatch" if name in names else "integration"}
        if image := case.get("required_image"):
            item["requiredImage"] = image
        result = results.get(name) if isinstance(results, dict) else None
        if isinstance(result, dict):
            item.update(reportedStatus=result.get("status"), observation=result.get("observation"))
        items.append(item)
    return {"acceptanceCases": items} if items else {}
