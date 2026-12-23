"""Relate a nested independent review to the source files in the project archive."""
from __future__ import annotations

from pathlib import Path

from .check_evidence import candidate_fingerprints, check_baseline_identity, file_fingerprints
from .check_specs import relative_check_path
from .project_task_workflow import combined_delivery_review
from .workflows.delivery.workbench_evidence import clean_workbench_head
from .workflows.dispatch_paths import registered_slice


def _latest_child(view, parent_id, template):
    return max((row for row in view.workers.values() if row["parent"] == parent_id
                and row["template"] == template and row["start_order"] >= view.phase_start),
               key=lambda row: row["start_order"], default=None)


def project_reviewer(view, definition):
    root = view.current_root() or {}
    direct = definition.workers[definition.entry].required_review
    if direct or not (nested := combined_delivery_review(definition)):
        return root, None, _latest_child(view, root.get("id"), direct)
    lead = _latest_child(view, root.get("id"), nested.name)
    return root, lead, _latest_child(view, lead["id"], nested.required_review) if lead else None


def review_checkout(lead, reviewer):
    expected = ((lead.get("created") or {}).get("dispatch_preflight") or {}).get("slice_checkout")
    actual = ((reviewer.get("created") or {}).get("dispatch_preflight") or {}).get("tool_directory")
    if not expected and actual in (None, "."):
        return None
    if (not relative_check_path(expected) or Path(expected).parts[:1] != (".worktrees",)
            or not actual or Path(actual) != Path(expected)):
        raise ValueError("独立终验未绑定到交付统筹的原候选工作树")
    return Path(expected)


def require_same_checkout_commit(workspace, factory, checkout):
    if factory is None or (workspace / checkout).resolve() != workspace / checkout:
        raise ValueError("独立终验的原候选工作树不可核对")
    tree = registered_slice(factory, workspace, checkout)
    candidate = clean_workbench_head(factory, workspace)
    if not candidate or clean_workbench_head(factory, tree) != candidate:
        raise ValueError("独立终验的候选工作树与项目整合提交不一致")
    return candidate


def project_review_scope(state, checkout):
    def relative(path):
        if not relative_check_path(path) or not Path(path).is_relative_to(checkout):
            raise ValueError("独立终验回执包含候选工作树之外的文件或工作目录")
        return Path(path).relative_to(checkout).as_posix()

    return {
        "checks": [{**item, "script": relative(item["script"]), "cwd": relative(item.get("cwd") or ".")}
                   for item in state["checks"]],
        "baseline_files": [relative(path) for path in state["baseline_files"]],
        "timeout_seconds": state["timeout_seconds"],
        "candidate_files": {relative(path): digest for path, digest in state["candidate_files"].items()},
    }


def project_review_receipt(workspace, state, checkout):
    projected = project_review_scope(state, checkout)
    original = [item["script"] for item in state["checks"]] + state["baseline_files"]
    mapped = [item["script"] for item in projected["checks"]] + projected["baseline_files"]
    actual = file_fingerprints(workspace, mapped)
    if actual is None or check_baseline_identity(state["checks"], {
        source: actual[target] for source, target in zip(original, mapped, strict=True)
    }, state["timeout_seconds"]) != state["baseline"]:
        raise ValueError("冻结版本的检查脚本或基准文件与本轮独立回执不一致")
    expected = projected["candidate_files"]
    if candidate_fingerprints(workspace, list(expected)) != expected:
        raise ValueError("冻结版本的候选文件与本轮独立回执不一致")
    if any(not (workspace / item["cwd"]).is_dir() for item in projected["checks"]):
        raise ValueError("冻结版本缺少独立终验的检查输入")
    projected["baseline"] = check_baseline_identity(projected["checks"], actual, projected["timeout_seconds"])
    return projected
