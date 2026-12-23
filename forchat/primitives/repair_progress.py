"""Observe report and repair progress independently of context presentation."""

from __future__ import annotations

from ..check_evidence import read_check_evidence
from .retry_policy import repeated_report
from .types import Report


class ReportProgress:
    """Detect identical rejected reports only while no other work is in flight."""

    def __init__(self):
        self.last = None
        self.count = 0

    def observe(self, runtime, worker, calls, reply, messages):
        if worker.report or len(calls) != 1 or calls[0]["name"] != "report" or runtime._mailbox_size(worker.id):
            self.last = None
            return ""
        with runtime._lock:
            children = [c for c in runtime.workers.values() if c.parent_id == worker.id]
            if any(
                c.status in ("pending", "running", "queued") or c.id in runtime._followups for c in children
            ):
                self.last = None
                return ""
            versions = tuple((c.id, c.delivery, c.status) for c in children)
        state = (worker.input_seq, versions, calls[0]["arguments"], reply)
        self.count = self.count + 1 if state == self.last else 1
        self.last = state
        decision = repeated_report(self.count)
        if decision == "warn":
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "相同报告已连续两次未获签收。请先处理上条反馈、派修或补交缺少的字段。"
                        "确实受阻时提交 FAIL 和未解决项，原样重交将保留问题并结束本轮。"
                    ),
                }
            )
        if decision == "stalled":
            return "相同报告连续三次未获签收，尚未完成。" + reply[:1500]
        return ""


def observe_repair_check(runtime, worker, result: str) -> None:
    limit = runtime.wf.workers[worker.template].repair_stall_limit
    if not limit:
        return
    evidence = read_check_evidence(result)
    if not evidence or not evidence["failed"] or not result.startswith("验收总结果：FAIL"):
        worker.repair_progress = {}
        return
    previous = worker.repair_progress
    same_baseline = previous.get("baseline") == evidence["baseline"]
    no_improvement = same_baseline and previous.get("result") == evidence["result"]
    distances = evidence.get("distances")
    best = previous.get("best_distances") if same_baseline else None
    if best is not None and distances is not None and len(best) == len(distances):
        improved = all(value <= old for value, old in zip(distances, best)) and any(
            value < old for value, old in zip(distances, best)
        )
        no_improvement = not improved
        distances = distances if improved else best
    unchanged = previous.get("unchanged", 0) + 1 if no_improvement else 0
    worker.repair_progress = {
        **evidence,
        "best_distances": distances,
        "unchanged": unchanged,
        "stalled": unchanged >= limit,
    }
    if unchanged >= limit:
        runtime.log.append(
            "repair_stalled",
            worker_id=worker.id,
            delivery=worker.delivery,
            **evidence,
            best_distances=distances,
            unchanged=unchanged,
        )


def stalled_repair_report(worker) -> Report | None:
    progress = worker.repair_progress
    if not progress.get("stalled"):
        return None
    failed = "、".join(progress["failed"])
    evidence = [f"baseline={progress['baseline']}", f"result={progress['result']}"]
    if "distances" in progress:
        evidence.extend([f"best_distances={progress['best_distances']}", f"distances={progress['distances']}"])
    return Report(
        worker_id=worker.id,
        status="failed",
        verdict="FAIL",
        summary=f"返修已停止：{failed} 在同一检查基准下连续 {progress['unchanged']} 次复验没有改善。",
        artifacts=list(dict.fromkeys([*worker.artifacts, *worker.written_paths])),
        unresolved=[f"失败检查：{failed}。请先确认输入、基准和实际差异，再决定如何继续。"],
        evidence=evidence,
    )
