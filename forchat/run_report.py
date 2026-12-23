"""Generate a compact post-run report from the event stream."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path

from .atomic_file import write_atomic_text
from .primitives import EventLog
from .primitives.run_delivery import delivery_file, phase_report_name, run_report_stamp
from .primitives.worker_events import (
    RunCompletion,
    WorkerEventView,
    observe_stopped_workers,
    project_worker_events,
)
from .run_operations import execution_ratio, observe_invocation, request_summary
from .run_timings import RunTimings
from .runs import detached_executor_status


def _read_tools(run_dir: Path) -> tuple[list[dict], int]:
    calls = []
    pending = defaultdict(list)
    unmatched = 0

    def records():
        yield from EventLog.iter_existing(run_dir, "tools", require_complete=True)
        # Rejection before admission has no execution. Resolve only a matching
        # pending call, without adding a second event to the saved conversation.
        if pending:
            for row in EventLog.iter_existing(run_dir, require_complete=True):
                if row["type"] == "tool_rejected" and row.get("reason") == "not_in_whitelist":
                    yield row

    for event in records():
        operation, unknown = observe_invocation(pending, event)
        unmatched += unknown
        if operation:
            calls.append(operation)
    return calls, unmatched + sum(map(len, pending.values()))


def _execution_lines(tools, preflight_rejected):
    if not tools and not preflight_rejected:
        return []
    statuses = Counter(r["outcome"] for r in tools)
    actions = Counter(r["action"] for r in tools)
    denominator = statuses["ok"] + statuses["failed"]
    rate = (f"{statuses['ok']}/{denominator}（{execution_ratio(statuses):.1%}）"
            if denominator else "暂无已执行结果")
    requests = request_summary(statuses, preflight_rejected)
    lines = [
        f"- 工具执行成功率 {rate}。命令返回非零或测试发现缺陷，仍保留项目未通过的结论。",
        f"- 执行失败 {statuses['failed']}，拒绝 {statuses['denied']}，参数无效 {statuses['invalid']}，"
        f"暂存或等待 {statuses['pending']}，未知 {statuses['unknown']}。后四项不参与执行成功率。",
        f"- 命令结果未达预期 {actions['command_failed']}，检查未通过 {actions['check_failed']}，"
        f"符合预期的负测 {actions['expected_negative']}，空读取 {actions['empty']}。",
    ]
    if requests['settledRequests']:
        lines.append(f"- 工具请求成功率 {statuses['ok']}/{requests['settledRequests']}（{requests['requestSuccessRate']:.2%}）。"
                     f"计入参数无效、拒绝和执行前退回的 {preflight_rejected} 次请求，排除待处理和未知结果。")
    return lines


def _success_lines(view, timings, receipts, unmatched, roots):
    children = {wid: row for wid, row in view.workers.items() if row["parent"] and row["created"]}
    final = {wid for wid, row in children.items() if row["status"] == "done"
             and (row.get("report") or {}).get("verdict") == "PASS"}
    first = sum(timings.first_verdicts.get(wid) == "PASS" for wid in children)
    once = sum(children[wid]["delivery"] == 1 for wid in final)
    total = len(children)
    lines = ["", "## 交付与工具", ""]
    if total:
        lines.append(f"- 内部 Worker 首轮通过 {first}/{total}，仅一轮就完成 {once}/{total}，最终通过 {len(final)}/{total}。")
    groups = {"内部 Worker": children, "主控": roots, "全部": receipts}
    actions = []
    for label, team in groups.items():
        total = sum(receipts[wid].total() for wid in team)
        if total:
            count = sum(receipts[wid]["ok"] for wid in team)
            actions.append(f"{label} {count}/{total}（{count / total:.1%}）")
    if actions:
        lines.append("- 单次动作达成率（含待补、等待与检查结果） " + "，".join(actions) + "。")
    if unmatched:
        lines.append(f"- 未配对 {unmatched} 条调用或结果记录，未计入比率。")
    if checks := timings.check_results:
        missing = f"缺联调结果 {checks['integration_missing']}，" if checks["integration_missing"] else ""
        lines.append(f"- 检查结果 {checks.total()} 批，通过 {checks['pass']}，检查未通过 {checks['check_failed']}，"
                     f"无法执行 {checks['check_unavailable']}，回执无效 {checks['receipt_unavailable']}，"
                     f"{missing}其他 {checks['other']}。")
    if notices := timings.tool_diagnostics:
        lines.append(f"- 工具诊断事件中，报错 {notices['tool_error']}，"
                     f"拒绝 {notices['tool_rejected'] + notices['tool_denied']}。"
                     "同一请求的诊断事件与执行回执只统计一次。")
    return lines if len(lines) > 3 else []


def _concurrency_stats(points: list[tuple[float, int]], end: float) -> tuple[int, int, float, float]:
    # Ignore idle gaps between run phases. Every running span includes the root
    # when it is active, including while it waits for other workers to finish.
    boundaries = [ts for ts, _ in points] + [end]
    spans = [(after - before, count) for (before, count), after in zip(points, boundaries[1:])
             if count and after > before]
    total = sum(seconds for seconds, _ in spans)
    if not total:
        return max((count for _, count in points), default=0), 0, 0.0, 0.0

    seconds_per_count: dict[int, float] = defaultdict(float)
    elapsed = tail_worker_seconds = quiet_second_half = 0.0
    tail_start = total * 0.8
    halfway = total / 2
    for seconds, count in spans:
        after = elapsed + seconds
        seconds_per_count[count] += seconds
        tail_worker_seconds += count * max(0.0, after - max(tail_start, elapsed))
        if count <= 2:
            quiet_second_half += max(0.0, after - max(halfway, elapsed))
        elapsed = after

    median = 0
    accumulated = 0.0
    for count, seconds in sorted(seconds_per_count.items()):
        accumulated += seconds
        if accumulated >= halfway:
            median = count
            break
    return max(seconds_per_count), median, tail_worker_seconds / (total - tail_start), quiet_second_half / halfway


def _required_review_template(run_dir: Path) -> str | None:
    """Read only the reviewer declared by the frozen definition, offline."""
    try:
        definition = json.loads((run_dir / "workflow.json").read_text(encoding="utf-8"))
        reviewer = definition["workers"][definition.get("entry", "root")]["required_review"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return reviewer if isinstance(reviewer, str) and reviewer else None


def _milestone_lines(run_dir: Path, view: WorkerEventView, starts: dict[str, float], roots: set[str]) -> list[str]:
    origin = min((starts[worker] for worker in roots if worker in starts), default=None)
    if origin is None:
        return []

    def first_started(name: str, workers: Iterable[str]) -> str:
        first = min(((starts[worker], worker) for worker in workers if worker in starts), default=None)
        if first is None:
            return f"- {name}: not started"
        timestamp, worker = first
        return f"- {name}: `+{max(0.0, timestamp - origin):.1f}s` (`{worker}`)"

    lines = [first_started("first-child-start", (wid for wid, row in view.workers.items() if row["parent"]))]
    if reviewer := _required_review_template(run_dir):
        lines.append(first_started("first-required-review-start",
                                   (wid for wid, row in view.workers.items()
                                    if row["parent"] in roots and row["template"] == reviewer)))
    return lines


def _render_run_report(run_dir: Path) -> tuple[str, RunCompletion | None]:
    timings = RunTimings()
    events = EventLog.iter_existing(run_dir, require_complete=True)
    view = project_worker_events(timings.collect(events), WorkerEventView(running_counts=[]))
    executor = detached_executor_status(run_dir)
    view = observe_stopped_workers(view, executor)
    last = view.finished or {}
    report = view.latest_report(root_only=True) or {}
    workers = []
    worker_count = 0
    for wid, row in view.workers.items():
        start = row["start"]
        if row["created"] is not None or start is not None:
            worker_count += 1
        if not start or start.get("type") != "worker_started":
            continue
        begin = float(start.get("ts", 0))
        interrupted = row["interrupted_at"]
        fallback = interrupted if interrupted is not None else last.get("ts", view.last_execution_ts)
        end = (row["done"] or {}).get("ts", fallback)
        workers.append({
            "id": wid,
            "start": begin,
            "end": max(begin, float(end)),
            "template": row["template"],
            "status": row["status"],
        })
    workers.sort(key=lambda item: item["end"] - item["start"], reverse=True)
    tools, unmatched = _read_tools(run_dir)
    outcomes = defaultdict(Counter)
    executions = defaultdict(Counter)
    receipts = defaultdict(Counter)
    tool_time = Counter()
    for tool in tools:
        executions[tool["tool"]][tool["outcome"]] += 1
        outcomes[tool["tool"]][tool["goal"]] += 1
        receipts[tool["worker"]][tool["goal"]] += 1
        tool_time[tool["tool"]] += tool["duration"]

    duration = float(last.get("elapsed", 0) or 0)
    status = last.get("status") or ("done" if view.finished is not None else executor)
    peak, median, tail_avg, low_after_half = _concurrency_stats(view.running_counts or [], view.last_execution_ts)
    roots = {wid for wid, row in view.workers.items() if row["parent"] is None and row["created"] is not None}
    waits = [tool["duration"] for tool in tools if tool["worker"] in roots and tool["tool"] in ("wait", "wait_workers")]
    milestones = _milestone_lines(run_dir, view, timings.first_starts, roots)
    dispatches = [row for row in tools if row["tool"] in ("dispatch", "spawn_batch")]
    extra = len(timings.dispatch_errors - {(r["worker"], r["delivery"], r["id"]) for r in dispatches})
    if dispatches or extra:
        successes = sum(r["goal"] == "ok" for r in dispatches)
        milestones.append(f"- 派工尝试 {len(dispatches) + extra} 次，达成 {successes} 次，配对外异常 {extra} 次。")
    if waits:
        milestones.append(f"- root wait_workers: `{sum(waits):.1f}s` across {len(waits)} returned calls")
    worker_counts = [f"- workers: `{worker_count}`"]
    if unstarted := worker_count - len(workers):
        worker_counts.append(f"- current deliveries without a start: `{unstarted}`")
    lines = [
        "# Run Report",
        run_report_stamp(view.completion),
        "",
        f"- run: `{run_dir.name}`",
        f"- status: `{status}`",
        *worker_counts,
        f"- elapsed: `{duration:.1f}s`",
        f"- tokens: `{last.get('total_tokens', 0)}/{last.get('budget_limit', 0)}`",
        f"- verdict: `{report.get('verdict', '?')}`",
        f"- peak-concurrency: `{peak}` (includes root); median: `{median}`; tail-20%: `{tail_avg:.1f}`; "
        f"second-half-≤2: `{low_after_half:.1%}`",
        *_execution_lines(tools, timings.preflight_rejected),
        *timings.report_lines(),
        *milestones,
        *_success_lines(view, timings, receipts, unmatched, roots),
        "",
        "## Worker duration (current delivery)",
        "",
        "耗时取当前交付。最长排队与工具达成数覆盖该实例的所有交付轮次。缺少配对记录时显示 —。", "",
        "| worker | template | status | duration(s) | 交付轮次 | 最长排队(s) | 工具达成/配对 |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    for item in workers:
        wid = item["id"]
        queue = f"{timings.longest_queue[wid]:.1f}" if wid in timings.longest_queue else "—"
        counts = receipts[wid]
        rate = f"{counts['ok']}/{counts.total()}" if counts else "—"
        lines.append(f"| {wid} | {item['template']} | {item['status']} | {item['end'] - item['start']:.1f} | "
                     f"{view.workers[wid]['delivery']} | {queue} | {rate} |")
    lines += ["", "## Tools", "",
              "| 工具 | 执行完成 | 执行失败 | 拒绝 | 参数无效 | 暂存或等待 | 未知 |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for name, totals in sorted(executions.items(), key=lambda pair: -pair[1].total()):
        counts = " | ".join(str(totals[k]) for k in ("ok", "failed", "denied", "invalid", "pending", "unknown"))
        lines.append(f"| {name} | {counts} |")
    lines += ["", "### 动作目标与检查结果", "",
              "按可配对回执统计。符合预期的负测计为达成。待补报告、等待到期和暂未合并单列为待处理。"
              "以下按动作目标计数。检查发现缺陷会影响交付，不计为工具执行失败。", "",
              "| 工具 | 次数 | 达成 | 待处理 | 未通过 | 未知 | 累计秒数 |", "|---|---:|---:|---:|---:|---:|---:|"]
    for name, totals in sorted(outcomes.items(), key=lambda pair: -pair[1].total()):
        counts = " | ".join(str(totals[k]) for k in ("ok", "pending", "failed", "unknown"))
        lines.append(f"| {name} | {totals.total()} | {counts} | {tool_time[name]:.1f} |")
    if report.get("summary"):
        lines += ["", "## Final summary", "", str(report["summary"])]
    return "\n".join(lines) + "\n", view.completion


def render_run_report(run_dir: Path) -> str:
    return _render_run_report(run_dir)[0]


def write_run_report(run_dir: Path) -> Path:
    path = run_dir / "report.md"
    content, completion = _render_run_report(run_dir)
    try:
        write_atomic_text(path, content)
    except PermissionError:
        if completion is None or delivery_file(run_dir, path.name) is None:
            raise
        # On Windows, a reader can keep the previous report open past completion.
        path = run_dir / phase_report_name(completion)
        if path.is_symlink():
            raise
        write_atomic_text(path, content)
    return path
