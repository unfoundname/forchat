"""A check receipt tied to its declared file dependencies."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ..check_evidence import (
    DEFAULT_CHECK_TIMEOUT,
    candidate_fingerprints,
    check_baseline,
    check_key,
    check_scope_arguments,
    read_check_evidence,
    relative_check_path,
    unique_keys,
)

_PENDING_RECEIPT = "来源 worker 已接收新一轮任务，请等待本轮验收报告。"


def receipt_fields(receipt: dict) -> dict:
    return {key: receipt.get(key) for key in ("delivery", "checks", "baseline", "candidate_files")}


def matching_manifest(payload: bytes, receipt: dict) -> bool:
    baseline, files = receipt.get("baseline"), receipt.get("candidate_files")
    return bool(baseline and isinstance(files, dict) and files and
                json.loads(payload, object_pairs_hook=unique_keys) == {"baseline": baseline, "files": files})


def effective_check_scope(worker, template):
    return getattr(worker, "check_scope", None) or getattr(template, "check_scope", None)


def scope_baseline(root, scope) -> str | None:
    if root is None:
        return None
    declared = check_scope_arguments(scope)
    return check_baseline(root, declared["checks"], declared["baseline_files"], declared["timeout_seconds"])


def check_scope_cases(binding):
    """Read routed check states without treating a command plan as a check scope."""
    return binding.get("integration_cases", [case for case in binding.get("acceptance_cases", [])
                                             if "command" not in case])


def report_state_names(worker):
    return {case["name"] for case in check_scope_cases(worker.dispatch_preflight or {})}


def check_receipt_view(worker):
    receipt = worker.check_receipt
    if receipt is None or not receipt.current():
        return None
    return {"delivery": worker.delivery, "checks": receipt.checks,
            "baseline": receipt.baseline, "candidate_files": receipt.candidates}


def published_check_receipt_view(worker):
    """Show only the receipt attached to this report and still valid on disk."""
    published = worker.report.check_receipt if worker.report is not None else None
    if published is None:
        return None
    current = check_receipt_view(worker)
    return current if current == published else None


def report_receipt_view(worker, *, followup_pending=False) -> dict:
    if followup_pending and worker.report.check_receipt is not None:
        return {"check_receipt_note": _PENDING_RECEIPT}
    if receipt := published_check_receipt_view(worker):
        return {"check_receipt": receipt}
    if worker.report.check_receipt is not None:
        return {"check_receipt_note": "已附回执不再匹配当前候选或基准。请让验收 worker 重新核对。"}
    if worker.check_receipt is not None:
        return {"check_receipt_note":
                "本轮报告未附回执。需要交接时，请让验收 worker 核对当前候选后用 include_check_receipt 提交。"}
    return {}


def wait_receipt_lines(workers) -> list[str]:
    receipts = {worker.id: proof for worker in workers if (proof := published_check_receipt_view(worker))}
    lines = ["@@CHECK_RECEIPTS " + json.dumps(receipts, ensure_ascii=False, separators=(",", ":"))]
    if receipts:
        lines.append("宿主已核验当前候选哈希。仅已完成的通过报告可用于 required_check_receipt。"
                     "集成检查仍按任务执行。")
    return lines


def _names(paths):
    if not isinstance(paths, list) or not all(relative_check_path(path) for path in paths):
        return None
    return {Path(path).as_posix() for path in paths}


def same_check_scope(args: dict, scope: dict) -> bool:
    checks = args.get("checks")
    def identity(check):
        return check_key(check), check.get("covers"), check.get("parallel", False), check.get("timeout_seconds")

    return (isinstance(checks, list)
            and [identity(item) for item in checks] == [identity(item) for item in scope["checks"]]
            and _names(args.get("candidate_files")) == _names(scope["candidate_files"])
            and _names(args.get("baseline_files") or []) == _names(scope.get("baseline_files", [])))


def check_handoff_receipt(root, source, request, *, expected_baseline=None, expected_scope=None,
                          followup_pending=False):
    """Validate a published receipt in the same workspace just before dispatch."""
    if not isinstance(request, dict) or set(request) != {"worker_id", "delivery", "baseline", "candidate_files"}:
        return None, "required_check_receipt 需要 worker_id、delivery、baseline 和 candidate_files"
    candidates = _names(request["candidate_files"])
    if (not isinstance(request["worker_id"], str) or not request["worker_id"].strip()
            or type(request["delivery"]) is not int or request["delivery"] < 1
            or not isinstance(request["baseline"], str) or not request["baseline"].strip()
            or not candidates):
        return None, "required_check_receipt 的回执标识或候选文件无效"
    if root is None:
        return None, "回执交接需要已绑定的共享工作区"
    if followup_pending:
        return None, _PENDING_RECEIPT
    if source is None or source.status != "done" or source.report is None or source.report.verdict != "PASS":
        return None, "来源 worker 没有已完成的通过报告"
    if source.delivery != request["delivery"]:
        return None, "来源 worker 的交付轮次已变化"
    if source.report.check_receipt is None:
        return None, "来源报告未附验收回执"
    bound = source.check_receipt
    if bound is None:
        return None, "报告回执已失效，请按当前候选和检查基准重新验收"
    if bound.workspace != root:
        return None, "报告回执来自其他工作区"
    current = published_check_receipt_view(source)
    if current is None:
        return None, "报告回执与当前候选或检查基准不匹配"
    if expected_scope is not None:
        expected_candidates = _names(expected_scope["candidate_files"])
        if set(current["candidate_files"]) != expected_candidates or candidates != expected_candidates:
            return None, "回执的候选覆盖与工作流验收声明不匹配"
        if expected_baseline is None:
            expected_baseline = scope_baseline(root, expected_scope)
    if (expected_scope is not None or expected_baseline is not None) and (
        current["baseline"] != expected_baseline or request["baseline"] != expected_baseline
    ):
        return None, "回执的基准与工作流验收声明不匹配"
    if current["baseline"] != request["baseline"] or set(current["candidate_files"]) != candidates:
        return None, "回执的基准或候选覆盖与派发声明不匹配"
    return {"worker_id": source.id, **current}, None


@dataclass(frozen=True)
class CheckReceipt:
    workspace: Path
    checks: list[dict]
    references: list[str]
    timeout: float
    baseline: str
    candidates: dict[str, str]
    dependencies: frozenset[Path]
    working_dirs: tuple[Path, ...]
    observed_cases: frozenset[str] = frozenset()

    def state(self) -> dict:
        return {
            "workspace": str(self.workspace),
            "checks": self.checks,
            "baseline_files": self.references,
            "timeout_seconds": self.timeout,
            "baseline": self.baseline,
            "candidate_files": self.candidates,
            "working_dirs": [str(path) for path in self.working_dirs],
            **({"observed_cases": sorted(self.observed_cases)} if self.observed_cases else {}),
        }

    def current(self) -> bool:
        try:
            cwd = tuple((self.workspace / (check.get("cwd") or ".")).resolve() for check in self.checks)
        except (OSError, RuntimeError, ValueError):
            return False
        return (cwd == self.working_dirs
                and self.baseline == check_baseline(self.workspace, self.checks, self.references, self.timeout)
                and self.candidates == candidate_fingerprints(self.workspace, list(self.candidates)))


def bind_check_receipt(root, scope, args, result, *, observed_cases=()) -> CheckReceipt | None:
    """Only a receipt covering exactly the declared scope earns reuse."""
    if root is None or not result.startswith("验收总结果：PASS"):
        return None
    evidence = read_check_evidence(result)
    if not evidence or evidence["failed"]:
        return None
    return _receipt(root, scope, args, evidence["baseline"], evidence.get("candidate_files"), observed_cases)


def restore_check_receipt(root, scope, state) -> CheckReceipt | None:
    if root is None or scope is None or not isinstance(state, dict) or state.get("workspace") != str(root):
        return None
    hashes = state.get("candidate_files")
    if not isinstance(hashes, dict):
        return None
    observed = state.get("observed_cases", [])
    if not isinstance(observed, list) or not all(isinstance(name, str) for name in observed):
        return None
    receipt = _receipt(root, scope, {**state, "candidate_files": list(hashes)}, state.get("baseline"), hashes, observed)
    if receipt is None or receipt.state()["working_dirs"] != state.get("working_dirs"):
        return None
    return receipt


def handoff_receipt_current(root, state, *, expected_baseline=None) -> bool:
    """Revalidate the version of the receipt frozen by the host at dispatch."""
    if not isinstance(state, dict) or not isinstance(state.get("candidate_files"), dict):
        return False
    if expected_baseline is not None and state.get("baseline") != expected_baseline:
        return False
    scope = {**state, "candidate_files": list(state["candidate_files"])}
    return restore_check_receipt(root, scope, state) is not None


def worker_handoff_receipt_current(worker, root: Path | None) -> bool:
    preflight = worker.dispatch_preflight or {}
    return handoff_receipt_current(root, preflight.get("check_receipt_state"),
                                   expected_baseline=preflight.get("check_scope_baseline"))


def _receipt(root, scope, args, baseline, hashes, observed_cases) -> CheckReceipt | None:
    if not same_check_scope(args, scope):
        return None
    if not isinstance(baseline, str) or not isinstance(hashes, dict) or set(hashes) != _names(args["candidate_files"]):
        return None
    checks = args["checks"]
    references = args.get("baseline_files") or []
    timeout = args.get("timeout_seconds", DEFAULT_CHECK_TIMEOUT)
    if "timeout_seconds" in scope and (timeout != scope["timeout_seconds"] or baseline != scope_baseline(root, scope)):
        return None
    try:
        working_dirs = tuple((root / (check.get("cwd") or ".")).resolve() for check in checks)
        dependencies = frozenset(
            (root / path).resolve() for path in (*hashes, *references, *(check["script"] for check in checks))
        )
    except (OSError, RuntimeError, ValueError):
        return None
    receipt = CheckReceipt(
        root, checks, references, timeout,
        baseline, hashes, dependencies, working_dirs, frozenset(observed_cases),
    )
    return receipt if receipt.current() else None
