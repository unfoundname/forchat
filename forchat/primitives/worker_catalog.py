"""可复用 worker 模板库：workers/<name>/worker.json + role.md。

workflow 里的 worker 可以写 `"use": "<name>"`，加载时把模板作为默认值，
workflow 自己的字段覆盖；`tools` / `skills` 是**追加**，其余字段覆盖。
再指定 specialize 时沿用本工作流的执行模板，只从库中引入专业说明、指令和技能。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..tool_aliases import current_instructions, current_tool_names

DEFAULT_DIR = "workers"


class CatalogError(RuntimeError):
    pass


@dataclass
class WorkerCatalog:
    entries: dict[str, dict] = field(default_factory=dict)
    root: Path = field(default_factory=Path.cwd)

    def names(self) -> list[str]:
        return sorted(self.entries)

    def get(self, name: str) -> dict | None:
        return self.entries.get(name)

    def mcp_tools(self, name: str) -> list[str]:
        return [t for t in self.entries[name].get("tools", []) if t.startswith("mcp__")]

    def summary(self, name: str) -> dict:
        """Public inventory separates specialist abilities from full template grants."""
        spec = self.entries[name]
        profile = spec.get("capability")
        tools = self.mcp_tools(name)
        description = spec.get("description") or name
        if tools:
            description += " 原模板需连接相应 MCP。"
        if profile:
            description = "需求派工 · " + profile["description"] + " 原模板 · " + description
        row = {"name": name, "description": description, "mcp_tools": tools,
               "standalone": not (spec.get("can_spawn") or spec.get("min_children")
                                  or spec.get("require_check_receipt"))}
        if profile:
            row["capability"] = {"description": profile["description"], "skills": list(profile.get("skills", []))}
        return row


def worker_role(name: str, spec: dict, base: Path) -> str:
    """Resolve the same role text and diagnostics for ordinary and specialized templates."""
    filename = spec.get("role_file")
    if not filename:
        role = spec.get("role")
        if not isinstance(role, str) or not role.strip():
            raise CatalogError(f"worker {name} 必须提供 role 或 role_file")
        return role
    if not isinstance(filename, str):
        raise CatalogError(f"worker {name} 的 role_file 必须是路径字符串")
    path = (base / filename).resolve()
    if not path.is_file():
        raise CatalogError(f"worker {name} 的 role_file 不存在：{path}")
    return path.read_text(encoding="utf-8")


def _overlay(name: str, defaults: dict, spec: dict) -> dict:
    """Use one append-and-deduplicate rule for inherited tool and skill lists."""
    merged = dict(defaults)
    for key, value in spec.items():
        if key in ("use", "specialize"):
            continue
        if key in ("tools", "skills") and isinstance(value, list):
            original = merged.get(key, [])
            if not isinstance(original, list) or any(
                    not isinstance(v, str) or not v.strip() for v in [*original, *value]):
                raise CatalogError(f"worker {name} 的 {key} 必须是非空字符串组成的数组")
            value = list(dict.fromkeys([*original, *value]))
        merged[key] = value
    return merged


def _capability(profile, location):
    if (not isinstance(profile, dict) or set(profile) - {"description", "role", "skills"}
            or any(not isinstance(profile.get(k), str) or not profile[k].strip()
                   for k in ("description", "role"))
            or not isinstance(profile.get("skills", []), list)
            or any(not isinstance(k, str) or not k.strip() for k in profile.get("skills", []))):
        raise CatalogError(f"{location} 的 capability 只接受非空 description、role 和可选技能列表 skills")
    return {"description": profile["description"], "role": current_instructions(profile["role"]),
            "skills": list(profile.get("skills", []))}


def _specialize(name, source, entry, workers, base):
    parent = workers.get(source) if isinstance(source, str) else None
    if (not isinstance(parent, dict) or source == name
            or parent.get("dispatch_acceptance") != "requirement" or not parent.get("implementation_worktree")):
        raise CatalogError(f"worker {name} 的 specialize 须引用本工作流的基础实现模板")
    if "capability" not in entry:
        raise CatalogError(f"worker {name} 引用的库模板尚未提供独立的 capability")
    # Never inherit a library template's tools, hooks, budget, or dispatch grants.
    profile = _capability(entry["capability"], f"worker {name}")
    combined = _overlay(source, parent, profile)
    combined["role"] = worker_role(source, parent, base).rstrip() + "\n\n" + profile["role"]
    combined.pop("role_file", None)
    return combined


def resolve_worker_specs(workers: dict[str, Any], catalog: WorkerCatalog | None, base: Path = Path(".")) -> dict[str, Any]:
    """Apply catalog defaults before validating the workflow's effective templates."""
    resolved = {}
    # Resolve ordinary references before applying specialties, regardless of declaration order.
    special = [k for k, spec in workers.items() if isinstance(spec, dict) and "specialize" in spec]
    for name in [k for k in workers if k not in special] + special:
        spec = workers[name]
        if name in special and (not spec.get("use") or spec["specialize"] in special):
            raise CatalogError(f"worker {name} 的 specialize 须配合 use 引用基础实现模板")
        if not isinstance(spec, dict) or not spec.get("use"):
            resolved[name] = spec
            continue
        use = str(spec["use"])
        if catalog is None:
            raise CatalogError(f"worker {name} 使用了 use={use!r}，但没有可用的 workers/ 模板库")
        entry = catalog.get(use)
        if entry is None:
            raise CatalogError(f"worker {name} 引用了不存在的 worker 模板 {use!r}；可用：{catalog.names()}")
        defaults = (_specialize(name, spec["specialize"], entry, resolved, base)
                    if name in special else {k:v for k,v in entry.items() if k != "capability"})
        resolved[name] = _overlay(name, defaults, spec)
    return {name: resolved[name] for name in workers}


def catalog_dir(root: Path | str | None = None) -> Path:
    if root is not None:
        return Path(root)
    env = os.environ.get("FORCHAT_WORKERS")
    return Path(env) if env else Path.cwd() / DEFAULT_DIR


def catalog_dirs(root: Path | str | None = None) -> list[Path]:
    """Core workers plus official/installed extension packs."""
    if root is not None:
        return [Path(root)]
    env = os.environ.get("FORCHAT_WORKERS")
    if env:
        return [Path(env)]
    dirs = [Path.cwd() / DEFAULT_DIR]
    extensions = Path.cwd() / "extensions"
    if extensions.is_dir():
        dirs.extend(sorted(path / "workers" for path in extensions.iterdir()
                           if (path / "workers").is_dir()))
    return dirs


def load_worker_catalog(root: Path | str | None = None) -> WorkerCatalog:
    dirs = catalog_dirs(root)
    base = dirs[0]
    catalog = WorkerCatalog(root=base)
    for directory in dirs:
        if not directory.is_dir():
            continue
        for child in sorted(directory.iterdir()):
            manifest = child / "worker.json"
            if not (child.is_dir() and manifest.is_file()):
                continue
            try:
                raw = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise CatalogError(f"{manifest} 读不了：{exc}") from exc
            if not isinstance(raw, dict):
                raise CatalogError(f"{manifest} 必须是 JSON 对象")
            name = str(raw.pop("name", child.name))
            if "capability" in raw:
                raw["capability"] = _capability(raw["capability"], manifest)
            role_file = raw.pop("role_file", "role.md")
            role_path = child / str(role_file)
            if not role_path.is_file():
                raise CatalogError(f"{manifest} 的 role_file 不存在：{role_path}")
            raw["role"] = current_instructions(role_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(raw.get("tools"), list) and all(isinstance(t, str) for t in raw["tools"]):
                raw["tools"] = current_tool_names(raw["tools"])
            raw.pop("use", None)
            catalog.entries[name] = raw
    return catalog
