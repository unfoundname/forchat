"""Resolve the project task's selected workflow and any declared part."""
from __future__ import annotations

import json
import os
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from .check_specs import read_check_scope_input
from .run_definition import load_definition
from .workflow_package import SAFE_ID

WORKFLOW = "project-maintenance"
HEAVY_WORKFLOW = "heavy"
PROJECT_WORKFLOWS = {WORKFLOW: "项目持续更新", HEAVY_WORKFLOW: "Heavy · 重型项目开发"}


def workflow_digest(definition):
    """Include resolved templates and expanded role files in the handoff identity."""
    return definition_digest(definition.to_dict())


def definition_digest(record):
    value = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(value.encode("utf-8")).hexdigest()


def combined_delivery_review(definition):
    if definition.name != HEAVY_WORKFLOW:
        return None
    entry = definition.workers[definition.entry]
    delivery = definition.workers.get("delivery_lead")
    if (entry.require_delegated_pass and delivery and delivery.name in entry.can_spawn
            and delivery.require_delegated_pass and delivery.required_review == "final_verify"
            and delivery.required_review in delivery.can_spawn):
        return delivery
    return None


def project_task_workflow(session_workflow: str | None, *, manager=None) -> dict[str, str]:
    workflow = WORKFLOW if session_workflow is None else session_workflow
    if not isinstance(workflow, str) or not SAFE_ID.fullmatch(workflow):
        raise ValueError("无效的项目工作流 ID")
    registry = getattr(manager, "workflow_registry", None)
    record = registry.get(workflow) if registry and workflow not in PROJECT_WORKFLOWS else None
    return {"id": workflow, "name": (record or {}).get("name") or PROJECT_WORKFLOWS.get(workflow, workflow)}


def load_project_task_workflow(manager, workflow: str, *, package=None):
    project_task_workflow(workflow)
    registry = getattr(manager, "workflow_registry", None)
    record = registry.get(workflow) if registry is not None else None
    if record is not None and not record.get("enabled", True):
        raise ValueError(f"{workflow} 工作流未启用")
    package = package or manager.workflow_path(workflow)
    if package is None:
        raise ValueError(f"{PROJECT_WORKFLOWS.get(workflow, workflow)}工作流尚未安装")
    definition = load_definition(package)
    if workflow == HEAVY_WORKFLOW:
        if definition.name != workflow or not (definition.workers[definition.entry].required_review
                                                or combined_delivery_review(definition)):
            raise ValueError("这版 Heavy 缺少独立验收门禁，不能启动项目任务")
    return package, definition


def run_part(definition, part_id):
    """Keep one projected part and its public label together."""
    if part_id is None:
        return definition, {}
    if not isinstance(part_id, str) or part_id not in definition.parts:
        raise ValueError("请选择此工作流已声明的运行范围")
    part = definition.parts[part_id]
    return definition.select_part(part_id), {"part_id": part_id, "part_name": part["name"]}


def verification_only(definition):
    """Freeze a complete Heavy run whose delivery consists of verified source."""
    from .workflows import WorkflowError

    entry = definition.workers[definition.entry]
    if (definition.name != HEAVY_WORKFLOW or entry.name != "root"
            or entry.required_review != "final_verify" or "final_verify" not in entry.can_spawn):
        raise WorkflowError("--verify-only 需要主控直接派发独立终验的完整 Heavy 工作流")
    root = replace(entry, dispatch_acceptance="", owner_stages={}, require_checks=True,
                   tools=[tool for tool in entry.tools if tool != "bash"],
                   role=entry.role + "\n\n本轮由宿主冻结为源码与行为验收。整合提交后即派直属 final_verify，"
                   "用 run_checks 完成本轮整合检查，收到独验回执立即签报。本轮交付范围为已验证源码。")
    return replace(definition, workers={**definition.workers, root.name: root}, parts={})


def is_verification_only(definition):
    """Identify the source-verification entry in a saved workflow snapshot."""
    entry = definition.workers[definition.entry]
    return (definition.name == HEAVY_WORKFLOW and entry.name == "root" and entry.require_checks
            and entry.required_review == "final_verify" and not entry.dispatch_acceptance
            and not entry.owner_stages and "bash" not in entry.tools)


def pin_part_check_scope(definition, part_id, seed: Path, live: Path | None):
    """Pin a declared Heavy part input without changing the workflow package."""
    entry = definition.workers[definition.entry]
    if (definition.name != HEAVY_WORKFLOW or part_id is None or not entry.require_checks
            or entry.check_scope is not None or entry.check_scope_source is not None):
        return definition, None
    path = f"forchat-input/{part_id}-check-scope.json"
    for root in (seed, live):
        if root is None or not os.path.lexists(root / path):
            continue
        _, fingerprint = read_check_scope_input(root, path, part_id)
        pinned = replace(entry, check_scope_source={"path": path, "key": part_id, "sha256": fingerprint})
        return replace(definition, workers={**definition.workers, definition.entry: pinned}), fingerprint
    return definition, None


def project_task_workflow_options(manager, selected_workflow, part_id):
    workflow = project_task_workflow(selected_workflow, manager=manager)
    resolve = getattr(manager, "workflow_path", None)
    package = resolve(workflow["id"]) if resolve is not None else None
    if package is None:
        if part_id is not None:
            raise ValueError("请选择此工作流已声明的运行范围")
        return workflow
    _, definition = load_project_task_workflow(manager, workflow["id"], package=package)
    if definition.parts:
        workflow["parts"] = [{"id": key, "name": spec["name"]} for key, spec in definition.parts.items()]
    if part_id is not None:
        _, part = run_part(definition, part_id)
        workflow["part"] = {"id": part["part_id"], "name": part["part_name"]}
    return workflow
