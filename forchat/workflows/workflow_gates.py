"""Validate the tool prerequisites of declarative worker gates."""
from __future__ import annotations

from graphlib import CycleError, TopologicalSorter
from typing import Any

from ..check_specs import relative_check_path
from ..tool_aliases import TOOL_ALIASES, concrete_tool_name

_LIMIT_KEYS = {
    "max_concurrent", "max_depth", "max_workers", "max_wall_seconds",
    "max_total_tokens", "max_total_hard_tokens", "max_total_seconds", "max_total_cost_usd",
    "max_total_workers", "shared_workspace", "soft_wall_seconds",
}


def validate_limits(limits):
    if not isinstance(limits, dict):
        raise ValueError("limits 必须是对象")
    bad_limits = set(limits) - _LIMIT_KEYS
    if bad_limits:
        raise ValueError(f"limits 未知字段：{sorted(bad_limits)}")
    hard_total = limits.get("max_total_hard_tokens", 0)
    if not isinstance(hard_total, int) or hard_total < 0:
        raise ValueError("limits.max_total_hard_tokens 必须是非负整数（0 = 关闭）")
    if "shared_workspace" in limits and not isinstance(limits["shared_workspace"], bool):
        raise ValueError("limits.shared_workspace 必须是布尔值")
    if "max_total_workers" in limits and (
        not isinstance(limits["max_total_workers"], int) or limits["max_total_workers"] < 0
    ):
        raise ValueError("limits.max_total_workers 必须是非负整数（0 = 不限制）")


def bound_tools(tools, external):
    """An inventory entry alone grants no access to a conversation or run library."""
    if "memory" not in tools:
        return tools
    entry = (external or {}).get("memory")
    if entry and getattr(entry[1], "context_bound", False):
        return tools
    return [name for name in tools if name != "memory"]


def uses_implementation_worktrees(workflow, *, recursive=False) -> bool:
    """Inspect the selected templates, including frozen workflows and projected parts."""
    return any(template.implementation_worktree and (not recursive or template.name in template.can_spawn)
               for template in getattr(workflow, "workers", {}).values())


def deferred_acceptance(workflow):
    entry = getattr(workflow, "workers", {}).get(getattr(workflow, "entry", None))
    return bool(getattr(entry, "defer_acceptance", False))


def manages_project_commands(workflow):
    """An undelayed, coordination-only entry owns preparation and production."""
    entry = getattr(workflow, "workers", {}).get(getattr(workflow, "entry", None))
    return (deferred_acceptance(workflow) and getattr(entry, "coordination_only", False)
            and not getattr(entry, "command_after_dispatch", True))


def development_checks(workflow, template):
    return (deferred_acceptance(workflow) and template.dispatch_acceptance == "requirement"
            and template.implementation_worktree)


def can_dispatch_commit(template):
    return (template.dispatch_acceptance == "requirement" and bool(template.can_spawn)
            and (template.coordination_only or template.implementation_worktree))


def can_prepare_check_scope(implementation_worktree, require_checks, can_spawn, shared_check_script):
    return implementation_worktree is True and require_checks is True and bool(can_spawn) and not shared_check_script


def can_bootstrap_check_scope(template):
    if template.dispatch_acceptance == "requirement":
        return True
    return not template.require_dispatch_check_scope and template.dispatch_acceptance in ("", "states") and (
        can_prepare_check_scope(template.implementation_worktree, template.require_checks,
                                template.can_spawn, template.shared_check_script)
    )


def completion_errors(name: str, spec: dict, tools: list[str],
                       can_spawn: list[str], hook_map: dict) -> list[str]:
    errors: list[str] = []
    if type(spec.get("explicit_tools", False)) is not bool:
        errors.append(f"worker {name} 的 explicit_tools 必须是布尔值")
    if {"rename", "update_worker_status"} <= set(tools):
        errors.append(f"worker {name} 只能选择 rename 或 update_worker_status")
    for alias, concrete in TOOL_ALIASES.items():
        if alias in tools and concrete in tools:
            errors.append(f"worker {name} 只能选择 {alias} 或已有的 {concrete} 工具名")
    if type(spec.get("one_per_parent", False)) is not bool:
        errors.append(f"worker {name} 的 one_per_parent 必须是布尔值")
    starts = hook_map.get("on_start", [])
    start_targets = []
    if isinstance(starts, list):
        start_targets = [entry["spawn"] for entry in starts if isinstance(entry, dict) and "spawn" in entry]
    repair = spec.get("self_repair", False)
    if not isinstance(repair, bool):
        errors.append(f"worker {name} 的 self_repair 必须是布尔值")
    elif repair and "report" not in tools:
        errors.append(f"worker {name} 的 self_repair 需要 report 工具")
    delay = spec.get("command_after_dispatch", False)
    scoped = spec.get("require_dispatch_check_scope", False)
    if type(spec.get("implementation_worktree", False)) is not bool:
        errors.append(f"worker {name} 的 implementation_worktree 必须是布尔值")
    acceptance = spec.get("dispatch_acceptance", "")
    if "shared_check_script" in spec:
        script = spec["shared_check_script"]
        if acceptance not in ("states", "review") or not relative_check_path(script) or not script.endswith(".py"):
            errors.append(f"worker {name} 的 shared_check_script 需要 states/review 和项目内 Python 脚本")
    if acceptance not in ("", "states", "review", "commands", "requirement"):
        errors.append(f"worker {name} 的 dispatch_acceptance 只支持 states、review、commands 或 requirement")
    plan = spec.get("require_acceptance_plan", False)
    coordinator = spec.get("coordination_only", False)
    defer = spec.get("defer_acceptance", False)
    if type(spec.get("preflight_before_package", False)) is not bool:
        errors.append(f"worker {name} 的 preflight_before_package 必须是布尔值")
    if type(defer) is not bool or defer and not coordinator:
        errors.append(f"worker {name} 的 defer_acceptance 只能由需求统筹入口开启")
    if type(coordinator) is not bool or coordinator and (
            not plan or (not delay and not defer) or not spec.get("explicit_tools")
            or spec.get("command_scope") or "wait_workers" not in tools
            or {"git", "write_delivery_manifest"}.intersection(tools)):
        errors.append(f"worker {name} 的 coordination_only 要求需求统筹和显式工具，使用统一的 bash 入口")
    if type(plan) is not bool or plan and (
            acceptance != "requirement" or "spawn_batch" not in tools or "spawn" in tools or not can_spawn):
        errors.append(f"worker {name} 的 require_acceptance_plan 需要按需求批派并只用 spawn_batch 派工")
    if acceptance == "requirement":
        if not spec.get("require_checks") or not spec.get("require_delegated_pass"):
            errors.append(f"worker {name} 的需求交付须启用 require_checks 和 require_delegated_pass")
        if scoped or spec.get("one_per_parent") or spec.get("check_scope") or spec.get("check_scope_source"):
            errors.append(f"worker {name} 的需求验收按实例绑定，允许同级多项独立派发")
    deferred = acceptance == "states" and can_prepare_check_scope(
        spec.get("implementation_worktree"), spec.get("require_checks"), can_spawn, spec.get("shared_check_script"))
    if acceptance in ("states", "review") and not (scoped or deferred):
        errors.append(f"worker {name} 的状态验收必须绑定 check_scope")
    if acceptance == "commands":
        if "bash" not in tools:
            errors.append(f"worker {name} 的签收命令需要 bash")
        commands = spec.get("command_scope")
        if isinstance(commands, list) and any(isinstance(command, dict) for command in commands):
            errors.append(f"worker {name} 的签收命令与 command_scope 并用时仅允许命令数组，产物由派发计划声明")
    if "owner_stages" in spec:
        policies = spec["owner_stages"]
        if acceptance != "commands" or not isinstance(policies, dict) or not policies:
            errors.append(f"worker {name} 的 owner_stages 需要 commands 模式与非空职责映射")
        else:
            if spec.get("one_per_parent") is True and len(policies) != 1:
                errors.append(f"worker {name} 的单一实例签收计划须绑定唯一职责键")
            for owner, stages in policies.items():
                if not isinstance(owner, str) or not owner.startswith("owner:") or not isinstance(stages, dict) or not stages:
                    errors.append("owner_stages 需要职责和阶段名")
                    continue
                for stage, dependencies in stages.items():
                    if (not isinstance(stage, str) or not stage.strip() or not isinstance(dependencies, list)
                            or any(not isinstance(dep, str) or dep not in stages for dep in dependencies)):
                        errors.append("owner_stages 阶段和前置阶段无效")
                        break
                else:
                    try:
                        tuple(TopologicalSorter(stages).static_order())
                    except CycleError:
                        errors.append("owner_stages 不能形成循环依赖")
    candidate_output = spec.get("require_candidate_output", False)
    if type(candidate_output) is not bool or (candidate_output and not scoped):
        errors.append(f"worker {name} 的 require_candidate_output 需要布尔值，启用时须绑定派发检查范围")
    reading = spec.get("require_dispatch_reading", False)
    if type(reading) is not bool or (reading and "read" not in tools):
        errors.append(f"worker {name} 的 require_dispatch_reading 需要布尔值，启用时须授权 read")
    if type(scoped) is not bool or (scoped and not (spec.get("require_checks") and "run_checks" in tools)):
        errors.append(f"worker {name} 的 require_dispatch_check_scope 需要布尔值，启用时须要求并授权检查")
    if not isinstance(delay, bool):
        errors.append(f"worker {name} 的 command_after_dispatch 必须是布尔值")
    elif delay and not (
        "bash" in tools and can_spawn and {"spawn", "spawn_batch"}.intersection(tools)
    ):
        errors.append(f"worker {name} 的 command_after_dispatch 需要 bash 和实际派发能力")
    if spec.get("require_delegated_pass") is True and not start_targets and not (
            can_spawn and {"spawn", "spawn_batch"}.intersection(tools)):
        errors.append(f"worker {name} 的 require_delegated_pass 需要派发能力或 on_start 派发 hook")
    if "required_review" in spec:
        review = spec["required_review"]
        if not isinstance(review, str) or review == name or review not in can_spawn:
            errors.append(f"worker {name} 的 required_review 必须是可以直接派发的其他模板名")
        elif not {"spawn", "spawn_batch"}.intersection(tools) and review not in start_targets:
            errors.append(f"worker {name} 的 required_review 需要派发工具或直接派发复核者的 on_start hook")
    for gate, tool in (("require_checks", "run_checks"), ("require_hygiene", "repo_hygiene")):
        if spec.get(gate) is True and tool not in tools:
            errors.append(f"worker {name} 的 {gate} 要求授权工具 {tool}")
    writes = spec.get("min_writes", 0)
    if isinstance(writes, int) and writes > 0 and not file_write_operations(
        tools, require_check_receipt=spec.get("require_check_receipt") is True,
    ):
        errors.append(f"worker {name} 的 min_writes 要求授权文件写入工具，如 write_file")
    children = spec.get("min_children", 0)
    if isinstance(children, int) and children > len(start_targets):
        if not can_spawn:
            errors.append(f"worker {name} 的 min_children 要求非空 can_spawn 或足够的 on_start spawn hook")
        if not {"spawn", "spawn_batch"}.intersection(tools):
            errors.append(f"worker {name} 的 min_children 要求 spawn 或 spawn_batch")
    return errors


def file_write_operations(tools: list[str], *, require_check_receipt: bool) -> tuple[str, ...]:
    """Return the underlying write operations without extending a worker's tool allowlist."""
    concrete = {concrete_tool_name(name) for name in tools}
    operations = [name for name in ("write_file", "edit_file") if name in concrete]
    if require_check_receipt and "write_delivery_manifest" in tools and "write_file" not in operations:
        operations.insert(0, "write_file")
    return tuple(operations)


def _string_list(value: Any, label: str, errors: list[str]) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
        errors.append(f"{label} 必须是非空字符串组成的数组")
        return []
    return value
