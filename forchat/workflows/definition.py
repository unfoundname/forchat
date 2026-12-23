"""WorkflowDef：可加载的配置包。严格校验，任何拼写错误在加载期就报，不要留到运行期。

它不含任何业务：只有"有哪些 worker 模板、谁能派谁、预算多少、挂哪些 hook"。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ..check_specs import check_scope_problem, relative_check_path
from ..model_actions import operation_grants
from ..primitives import hooks
from ..primitives.types import Budget
from ..primitives.worker_catalog import (
    CatalogError,
    WorkerCatalog,
    load_worker_catalog,
    resolve_worker_specs,
    worker_role,
)
from ..tool_aliases import current_instructions, current_tool_names, with_tool_aliases
from .command_scope import ScopedCommand, parse_command_scope
from .runtime_specs import TOOL_SPECS, effective_tool_names
from .workflow_gates import _string_list, completion_errors, validate_limits
from .workflow_parts import part_workers, read_workflow_parts

BUILTIN_TOOLS = set(TOOL_SPECS)
KnownSkills = set[str] | dict[str, tuple[str, ...]]
_TOP_KEYS = {"name", "version", "entry", "limits", "workers", "parts", "shared_tools"}
_WORKER_KEYS = {
    "role", "role_file", "description", "can_spawn", "max_rounds", "max_steps", "context_tokens",
    "tools", "explicit_tools", "skills", "budget", "hooks",
    "use", "one_per_parent", "require_acceptance_plan", "coordination_only", "defer_acceptance", "preflight_before_package",
    "scope", "retries", "require_checks", "require_contracts", "require_coverage", "require_check_receipt",
    "require_hygiene", "min_children", "min_writes", "repair_stall_limit", "check_scope", "command_scope",
    "check_scope_source", "required_review", "require_delegated_pass", "command_after_dispatch", "self_repair",
    "require_dispatch_check_scope", "require_dispatch_reading", "require_candidate_output", "dispatch_acceptance", "owner_stages", "shared_check_script", "implementation_worktree",
}


class WorkflowError(ValueError):
    """配置包不合法。所有错误一次性报出来。"""


@dataclass
class WorkerTemplate:
    name: str
    role: str
    description: str = ""                  # 给父 worker 看的能力说明（spawn 目录用）
    can_spawn: list[str] = field(default_factory=list)
    max_rounds: int | None = None          # None = 不限轮数，由预算与墙钟兜底
    max_steps: int = 10000                 # 工具步数上限，0 = 不限
    context_tokens: int | None = None      # 上下文预算：超过就 compact/交接；None = 用模型窗口
    tools: list[str] = field(default_factory=list)
    explicit_tools: bool = False
    skills: list[str] = field(default_factory=list)
    budget: Budget = field(default_factory=Budget)
    hooks: dict[str, list[dict]] = field(default_factory=dict)
    scope: list[str] = field(default_factory=list)   # 模板级默认授权范围；空 = 继承父 worker
    retries: int = 0                                 # 仅对"瞬时错误"重跑该 worker，默认 0
    require_checks: bool = False                     # true = report 前必须 run_checks 全 PASS
    require_check_receipt: bool = False               # true = 派发时必须通过验收交接核对
    required_review: str | None = None               # PASS 前须由指定的直接子模板复核本轮交付
    require_contracts: bool = False                  # true = report 前必须所有契约 hash+checks 通过
    require_coverage: bool = False                   # true = report 前 surface 必须被契约 covers 覆盖
    require_hygiene: bool = False                    # true = report 前必须 repo_hygiene PASS
    min_children: int = 0                             # >0 = report 前必须至少派生这么多子 worker
    min_writes: int = 0                               # >0 = report 前必须至少有这么多写文件/编辑
    repair_stall_limit: int = 0                       # 同基准失败连续不变的复验次数，0 = 关闭
    check_scope: dict | None = None                    # 工作流声明的检查和完整文件依赖
    command_scope: tuple[ScopedCommand, ...] | None = None
    check_scope_source: dict[str, str] | None = None   # 开工前冻结的工作区 JSON 字段
    command_after_dispatch: bool = False
    coordination_only: bool = False
    defer_acceptance: bool = False
    preflight_before_package: bool = False
    require_dispatch_check_scope: bool = False
    require_dispatch_reading: bool = False
    require_candidate_output: bool = False
    dispatch_acceptance: str = ""
    require_acceptance_plan: bool = False
    shared_check_script: str = ""
    implementation_worktree: bool = False
    one_per_parent: bool = False
    owner_stages: dict = field(default_factory=dict)
    require_delegated_pass: bool = False             # 委派后每个直接子实例须交回有效 PASS
    self_repair: bool = False                        # 可修的未完成结果由本实例继续处理

    @property
    def coordinates_dispatch_cases(self) -> bool:
        return bool(self.can_spawn and not self.shared_check_script)


@dataclass
class WorkflowDef:
    name: str
    version: int
    entry: str
    limits: dict[str, Any]
    workers: dict[str, WorkerTemplate]
    base_dir: Path
    parts: dict[str, dict[str, str]] = field(default_factory=dict)
    shared_tools: tuple[str, ...] = ()

    def select_part(self, part_id: str) -> "WorkflowDef":
        """Freeze the selected entry and its reachable worker templates for a run."""
        if not isinstance(part_id, str) or part_id not in self.parts:
            raise WorkflowError(f"未知工作流分支：{part_id}")
        entry = self.parts[part_id]["entry"]
        return replace(self, entry=entry, workers=part_workers(self.workers, entry), parts={})

    def to_dict(self) -> dict[str, Any]:
        """还原成 workflow.json 的形状（子进程 worker 用）。"""
        return {
            "name": self.name,
            "version": self.version,
            "entry": self.entry,
            "limits": dict(self.limits),
            **({"parts": {key: dict(part) for key, part in self.parts.items()}} if self.parts else {}),
            **({"shared_tools": list(self.shared_tools)} if self.shared_tools else {}),
            "workers": {
                name: {
                    "role": tpl.role,
                    "description": tpl.description,
                    "can_spawn": list(tpl.can_spawn),
                    "max_rounds": tpl.max_rounds,
                    "max_steps": tpl.max_steps,
                    "context_tokens": tpl.context_tokens,
                    "tools": list(tpl.tools),
                    **({"explicit_tools": True} if tpl.explicit_tools else {}),
                    "skills": list(tpl.skills),
                    "budget": {
                        "tokens": tpl.budget.tokens,
                        "hard_tokens": tpl.budget.hard_tokens,
                        "wall_seconds": tpl.budget.wall_seconds,
                        **({"max_cost_usd": tpl.budget.max_cost_usd}
                           if tpl.budget.max_cost_usd is not None else {}),
                    },
                    "hooks": tpl.hooks,
                    "scope": list(tpl.scope),
                    "retries": tpl.retries,
                    "require_checks": tpl.require_checks,
                    **({"require_check_receipt": True} if tpl.require_check_receipt else {}),
                    **({"required_review": tpl.required_review} if tpl.required_review else {}),
                    **({"command_after_dispatch": True} if tpl.command_after_dispatch else {}),
                    **({"coordination_only": True} if tpl.coordination_only else {}),
                    **({"defer_acceptance": True} if tpl.defer_acceptance else {}),
                    **({"preflight_before_package": True} if tpl.preflight_before_package else {}),
                    **({"require_dispatch_check_scope": True} if tpl.require_dispatch_check_scope else {}),
                    **({"owner_stages": tpl.owner_stages} if tpl.owner_stages else {}),
                    **({"one_per_parent": True} if tpl.one_per_parent else {}),
                    **({"require_acceptance_plan": True} if tpl.require_acceptance_plan else {}),
                    **({"dispatch_acceptance": tpl.dispatch_acceptance} if tpl.dispatch_acceptance else {}),
                    **({"shared_check_script": tpl.shared_check_script} if tpl.shared_check_script else {}),
                    **({"implementation_worktree": True} if tpl.implementation_worktree else {}),
                    **({"require_candidate_output": True} if tpl.require_candidate_output else {}),
                    **({"require_dispatch_reading": True} if tpl.require_dispatch_reading else {}),
                    **({"self_repair": True} if tpl.self_repair else {}),
                    **({"require_delegated_pass": True} if tpl.require_delegated_pass else {}),
                    "require_contracts": tpl.require_contracts,
                    "require_hygiene": tpl.require_hygiene,
                    "require_coverage": tpl.require_coverage,
                    "min_children": tpl.min_children,
                    "min_writes": tpl.min_writes,
                    "repair_stall_limit": tpl.repair_stall_limit,
                    **({"check_scope": tpl.check_scope} if tpl.check_scope is not None else {}),
                    **({"check_scope_source": tpl.check_scope_source} if tpl.check_scope_source is not None else {}),
                    **({"command_scope": [item.to_config() for item in tpl.command_scope]}
                       if tpl.command_scope is not None else {}),
                }
                for name, tpl in self.workers.items()
            },
        }

    # ------------------------------------------------------------------ 加载
    @classmethod
    def load(
        cls,
        path: Path | str,
        known_tools: set[str] | None = None,
        known_skills: KnownSkills | None = None,
        worker_catalog: WorkerCatalog | None = None,
    ) -> "WorkflowDef":
        path = Path(path)
        if not path.is_file():
            raise WorkflowError(f"workflow 文件不存在：{path}")
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise WorkflowError(f"{path} 不是合法 JSON：{exc}") from exc
        # Frozen definitions contain resolved roles. Restoring them must not read
        # today's catalog, even if an unrelated extension is mid-update.
        nodes = raw.get("workers") if isinstance(raw, dict) else None
        try:
            catalog = worker_catalog
            if catalog is None and isinstance(nodes, dict) and any(
                    isinstance(node, dict) and node.get("use") for node in nodes.values()):
                catalog = load_worker_catalog()
        except CatalogError as exc:
            raise WorkflowError(str(exc)) from exc
        return cls.from_dict(
            raw, base_dir=path.parent, known_tools=known_tools,
            known_skills=known_skills, worker_catalog=catalog,
        )

    @classmethod
    def from_dict(
        cls,
        raw: dict[str, Any],
        base_dir: Path | str,
        known_tools: set[str] | None = None,
        known_skills: KnownSkills | None = None,
        worker_catalog: WorkerCatalog | None = None,
    ) -> "WorkflowDef":
        base = Path(base_dir)
        errors: list[str] = []

        if not isinstance(raw, dict):
            raise WorkflowError("workflow 顶层必须是对象")
        unknown = set(raw) - _TOP_KEYS
        if unknown:
            errors.append(f"顶层未知字段：{sorted(unknown)}")
        for key in ("name", "workers"):
            if key not in raw:
                errors.append(f"顶层缺少必填字段：{key}")
        if errors:
            raise WorkflowError("；".join(errors))

        limits = raw.get("limits") or {}
        try:
            validate_limits(limits)
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc

        workers_raw = raw["workers"]
        if not isinstance(workers_raw, dict) or not workers_raw:
            raise WorkflowError("workers 必须是非空对象")

        try:
            workers_raw = resolve_worker_specs(workers_raw, worker_catalog, base)
        except CatalogError as exc:
            raise WorkflowError(str(exc)) from exc

        names = set(workers_raw)
        templates: dict[str, WorkerTemplate] = {}
        allowed_tools = with_tool_aliases(set(BUILTIN_TOOLS) | set(known_tools or ()))
        shared = raw.get("shared_tools", [])
        if not isinstance(shared, list):
            raise WorkflowError("shared_tools 必须是工具名称数组")
        shared_tools = tuple(operation_grants(current_tool_names(_string_list(shared, "shared_tools", errors))))
        unknown_tools = set(shared_tools) - allowed_tools
        if unknown_tools:
            raise WorkflowError(f"shared_tools 包含未实现的工具：{sorted(unknown_tools)}")

        for name, spec in workers_raw.items():
            errors.extend(
                cls._check_worker(name, spec, names, base, templates, allowed_tools, known_skills, shared_tools)
            )
        if errors:
            raise WorkflowError("；".join(errors))

        entry = raw.get("entry", "root")
        if entry not in names:
            raise WorkflowError(f"entry 指向不存在的模板：{entry}")
        if templates[entry].require_check_receipt:
            raise WorkflowError(f"entry {entry} 不能要求派发验收回执")
        for template in templates.values():
            if template.require_acceptance_plan and (template.name != entry or not any(
                    templates[child].dispatch_acceptance == "requirement" for child in template.can_spawn)):
                raise WorkflowError("require_acceptance_plan 须由能派发子需求的入口模板启用")
            if template.required_review and "report" not in templates[template.required_review].tools:
                raise WorkflowError(f"{template.required_review} 作为 required_review 需要授权 report")
        try:
            parts = read_workflow_parts(raw.get("parts", {}), templates, entry)
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc

        return cls(
            name=raw["name"],
            version=int(raw.get("version", 1)),
            entry=entry,
            limits=limits,
            workers=templates,
            base_dir=base,
            parts=parts,
            shared_tools=shared_tools,
        )

    @classmethod
    def _check_worker(
        cls,
        name: str,
        spec: dict,
        names: set[str],
        base: Path,
        out: dict[str, WorkerTemplate],
        known_tools: set[str],
        known_skills: KnownSkills | None = None,
        shared_tools: tuple[str, ...] = (),
    ) -> list[str]:
        errors: list[str] = []
        if not isinstance(spec, dict):
            return [f"worker {name} 必须是对象"]

        unknown = set(spec) - _WORKER_KEYS
        if unknown:
            errors.append(f"worker {name} 未知字段：{sorted(unknown)}")
        description = spec.get("description", "")
        if not isinstance(description, str):
            errors.append(f"worker {name} 的 description 必须是字符串")

        try:
            role = worker_role(name, spec, base)
        except CatalogError as exc:
            errors.append(str(exc))
            role = ""

        can_spawn = _string_list(spec.get("can_spawn"), f"worker {name} 的 can_spawn", errors)
        for target in can_spawn:
            if target not in names:
                errors.append(f"worker {name} 想派生不存在的模板：{target}")

        declared = _string_list(spec.get("tools"), f"worker {name} 的 tools", errors)
        tools = operation_grants(current_tool_names([*declared, *shared_tools]))
        bad_tools = set(tools) - known_tools
        if bad_tools:
            errors.append(f"worker {name} 使用了未实现的工具：{sorted(bad_tools)}")
        commands = None
        if "command_scope" in spec:
            try:
                commands = parse_command_scope(spec["command_scope"])
            except ValueError as exc:
                errors.append(f"worker {name}：{exc}")
            if "bash" not in tools:
                errors.append(f"worker {name} 的 command_scope 要求授权工具 bash")

        skills = _string_list(spec.get("skills"), f"worker {name} 的 skills", errors)
        scope = _string_list(spec.get("scope"), f"worker {name} 的 scope", errors)
        if known_skills is not None:
            bad_skills = set(skills).difference(known_skills)
            if bad_skills:
                errors.append(f"worker {name} 挂载了不存在的技能：{sorted(bad_skills)}")
            if isinstance(known_skills, dict):
                authorized = effective_tool_names(tools, explicit_tools=spec.get("explicit_tools", False))
                for skill in skills:
                    missing = set(current_tool_names(known_skills.get(skill, ()))).difference(authorized)
                    if missing:
                        errors.append(f"worker {name} 的技能 {skill} 需要授权工具：{sorted(missing)}")

        max_rounds = spec.get("max_rounds")
        if max_rounds is not None and (not isinstance(max_rounds, int) or max_rounds < 1):
            errors.append(f"worker {name} 的 max_rounds 必须是正整数（不写 = 不限）")
        max_steps = spec.get("max_steps", 10000)
        if not isinstance(max_steps, int) or max_steps < 0:
            errors.append(f"worker {name} 的 max_steps 必须是非负整数")
        context_tokens = spec.get("context_tokens")
        if context_tokens is not None and (
                not isinstance(context_tokens, int) or context_tokens < 1000):
            errors.append(f"worker {name} 的 context_tokens 必须是 ≥1000 的整数（不写 = 模型窗口）")

        retries = spec.get("retries", 0)
        if not isinstance(retries, int) or retries < 0:
            errors.append(f"worker {name} 的 retries 必须是非负整数")

        require_checks = spec.get("require_checks", False)
        if not isinstance(require_checks, bool):
            errors.append(f"worker {name} 的 require_checks 必须是布尔值")
        require_check_receipt = spec.get("require_check_receipt", False)
        if type(require_check_receipt) is not bool:
            errors.append(f"worker {name} 的 require_check_receipt 必须是布尔值")
        check_scope = spec.get("check_scope")
        if check_scope is not None:
            if problem := check_scope_problem(check_scope):
                errors.append(f"worker {name}：{problem}")
            if require_checks is not True:
                errors.append(f"worker {name} 的 check_scope 需要 require_checks=true")
        check_scope_source = spec.get("check_scope_source")
        if check_scope_source is not None:
            required = {"path", "key"}
            if (not isinstance(check_scope_source, dict) or not required <= check_scope_source.keys()
                    or check_scope_source.keys() - (required | {"sha256"})):
                errors.append(f"worker {name} 的 check_scope_source 必须包含 path 和 key，可选 sha256")
            else:
                path, key = check_scope_source["path"], check_scope_source["key"]
                if (not relative_check_path(path) or path != Path(path).as_posix() or path == "."
                        or any(char in path for char in "\\:*?\x00")):
                    errors.append(f"worker {name} 的 check_scope_source.path 必须为明确的工作区相对文件路径")
                if not isinstance(key, str) or not key.strip():
                    errors.append(f"worker {name} 的 check_scope_source.key 必须为非空字符串")
                fingerprint = check_scope_source.get("sha256")
                if "sha256" in check_scope_source and (not isinstance(fingerprint, str) or len(fingerprint) != 64
                        or any(char not in "0123456789abcdef" for char in fingerprint)):
                    errors.append(f"worker {name} 的 check_scope_source.sha256 必须是小写十六进制 SHA-256")
            if check_scope is not None:
                errors.append(f"worker {name} 不能同时声明 check_scope 和 check_scope_source")
            if require_checks is not True and require_check_receipt is not True:
                errors.append(f"worker {name} 的 check_scope_source 需要 require_checks 或 require_check_receipt")

        require_contracts = spec.get("require_contracts", False)
        if not isinstance(require_contracts, bool):
            errors.append(f"worker {name} 的 require_contracts 必须是布尔值")

        require_coverage = spec.get("require_coverage", False)
        if not isinstance(require_coverage, bool):
            errors.append(f"worker {name} 的 require_coverage 必须是布尔值")
        delegated_pass = spec.get("require_delegated_pass", False)
        if not isinstance(delegated_pass, bool):
            errors.append(f"worker {name} 的 require_delegated_pass 必须是布尔值")

        require_hygiene = spec.get("require_hygiene", False)
        if not isinstance(require_hygiene, bool):
            errors.append(f"worker {name} 的 require_hygiene 必须是布尔值")

        min_children = spec.get("min_children", 0)
        if not isinstance(min_children, int) or min_children < 0:
            errors.append(f"worker {name} 的 min_children 必须是非负整数")

        min_writes = spec.get("min_writes", 0)
        if not isinstance(min_writes, int) or min_writes < 0:
            errors.append(f"worker {name} 的 min_writes 必须是非负整数")
        repair_stall_limit = spec.get("repair_stall_limit", 0)
        if type(repair_stall_limit) is not int or repair_stall_limit < 0:
            errors.append(f"worker {name} 的 repair_stall_limit 必须是非负整数")
        elif repair_stall_limit and "run_checks" not in tools:
            errors.append(f"worker {name} 的 repair_stall_limit 要求授权工具 run_checks")

        try:
            budget = Budget.from_dict(spec.get("budget"))
        except ValueError as exc:
            errors.append(f"worker {name}：{exc}")
            budget = Budget()

        hook_map = spec.get("hooks") or {}
        if not isinstance(hook_map, dict):
            errors.append(f"worker {name} 的 hooks 必须是对象")
            hook_map = {}
        for when, entries in hook_map.items():
            if when not in hooks.HOOK_WHEN:
                errors.append(f"worker {name} 未知 hook 时机：{when}")
                continue
            if not isinstance(entries, list):
                errors.append(f"worker {name} 的 {when} 必须是数组")
                continue
            for entry in entries:
                try:
                    hooks.validate_entry(entry, names)
                except ValueError as exc:
                    errors.append(f"worker {name}：{exc}")

        errors.extend(completion_errors(name, spec, tools, can_spawn, hook_map))

        if not errors:
            out[name] = WorkerTemplate(
                name=name,
                role=current_instructions(role),
                description=description,
                can_spawn=list(can_spawn),
                max_rounds=max_rounds,
                max_steps=max_steps,
                context_tokens=context_tokens,
                tools=list(tools),
                explicit_tools=spec.get("explicit_tools", False),
                skills=list(skills),
                budget=budget,
                hooks={k: list(v) for k, v in hook_map.items()},
                scope=list(scope),
                retries=int(spec.get("retries") or 0),
                require_checks=bool(spec.get("require_checks", False)),
                require_check_receipt=require_check_receipt,
                required_review=spec.get("required_review"),
                require_delegated_pass=delegated_pass,
                command_after_dispatch=spec.get("command_after_dispatch", False),
                coordination_only=spec.get("coordination_only", False),
                defer_acceptance=spec.get("defer_acceptance", False),
                preflight_before_package=spec.get("preflight_before_package", False),
                require_dispatch_check_scope=spec.get("require_dispatch_check_scope", False),
                owner_stages=spec.get("owner_stages", {}),
                one_per_parent=spec.get("one_per_parent", False),
                dispatch_acceptance=spec.get("dispatch_acceptance", ""),
                require_acceptance_plan=spec.get("require_acceptance_plan", False),
                shared_check_script=spec.get("shared_check_script", ""),
                implementation_worktree=spec.get("implementation_worktree", False),
                require_candidate_output=spec.get("require_candidate_output", False),
                require_dispatch_reading=spec.get("require_dispatch_reading", False),
                self_repair=spec.get("self_repair", False),
                require_contracts=bool(spec.get("require_contracts", False)),
                require_coverage=bool(spec.get("require_coverage", False)),
                require_hygiene=bool(spec.get("require_hygiene", False)),
                min_children=int(spec.get("min_children") or 0),
                min_writes=int(spec.get("min_writes") or 0),
                repair_stall_limit=repair_stall_limit,
                check_scope=check_scope,
                command_scope=commands,
                check_scope_source=check_scope_source,
            )
        return errors
