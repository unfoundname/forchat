"""Read-only workflow template inventory for the orchestration page."""
from __future__ import annotations

import json
from collections.abc import Iterable
from hashlib import sha256
from pathlib import Path
from typing import Any

from .model_actions import model_names
from .primitives.worker_catalog import WorkerCatalog, load_worker_catalog
from .run_definition import load_definition
from .skills import available_skills
from .workflow_package_files import workflow_package_file
from .workflows.definition import WorkflowDef
from .workflows.runtime_specs import effective_tool_names


def _workflow_source(item: dict) -> tuple[Path, bytes, dict]:
    path = workflow_package_file(Path(item["path"]), Path("workflow.json"))
    content = path.read_bytes()
    raw = json.loads(content)
    if not isinstance(raw, dict):
        raise ValueError("工作流定义必须是 JSON 对象。")
    return path, content, raw


def _workers(raw: dict) -> dict:
    workers = raw.get("workers")
    return workers if isinstance(workers, dict) else {}


def _role_source(root: Path, value: Any) -> tuple[str, Path]:
    if not isinstance(value, str):
        raise ValueError("提示词必须引用工作流包内的文本文件。")
    relative = Path(value)
    if relative.suffix.lower() not in {".md", ".markdown", ".txt", ".prompt"}:
        raise ValueError("提示词必须引用工作流包内的文本文件。")
    return relative.as_posix(), workflow_package_file(root, relative)


def _compile(path: Path, raw: dict, catalog: WorkerCatalog | None = None) -> tuple[WorkflowDef, dict[str, tuple[str, Path]]]:
    roles = {
        name: _role_source(path.parent, spec["role_file"])
        for name, spec in _workers(raw).items()
        if isinstance(spec, dict) and spec.get("role_file")
    }
    return load_definition(path, worker_catalog=catalog), roles


def portable_workflow_definition(item: dict) -> dict:
    path, _, raw = _workflow_source(item)
    definition, _ = _compile(path, raw)
    return definition.to_dict()


def _worker_tools(effective):
    permissions = effective.get("tools", [])
    if not isinstance(permissions, list) or not all(isinstance(name, str) for name in permissions):
        return []
    return model_names(effective_tool_names(permissions, explicit_tools=effective.get("explicit_tools", False)))


def workflow_worker_detail(item: dict, name: str) -> dict:
    """Read a catalog worker's declaration and the configuration used by the runtime."""
    path, source, raw = _workflow_source(item)
    spec = _workers(raw).get(name)
    if not isinstance(spec, dict):
        raise KeyError(name)
    catalog = load_worker_catalog() if spec.get("use") else None
    definition, roles = _compile(path, raw, catalog)
    effective = definition.to_dict()["workers"][name]
    role_file, role_bytes = None, b""
    if name in roles:
        role_file, role_path = roles[name]
        role_bytes = role_path.read_bytes()
        decoded = role_bytes.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        if decoded != effective["role"]:
            raise ValueError("提示词内容已变化，请重新打开节点。")
    if source != path.read_bytes():
        raise ValueError("工作流定义已变化，请重新打开节点。")
    encoded = json.dumps(effective, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    skills = available_skills(path.parent) if effective["skills"] else {}
    skill_digests = [sha256(skills[key].path.read_bytes()).digest() for key in effective["skills"]]
    inherited = catalog.get(spec["use"]) if catalog else None
    if inherited and spec.get("specialize"):
        inherited = inherited["capability"]
    return {
        "name": name,
        "version": definition.version,
        "baseDigest": sha256(b"\0".join((source, role_bytes, encoded, *skill_digests))).hexdigest(),
        "raw": spec,
        "effective": effective,
        "modelTools": _worker_tools(effective),
        **({"inherited": inherited} if inherited else {}),
        "skillDocuments": {key: {"body": skills[key].body, "description": skills[key].description}
                          for key in effective["skills"] if key in skills},
        **({"roleFile": role_file} if role_file else {}),
    }


def workflow_templates(catalog: Iterable[dict]) -> list[dict]:
    templates: list[dict] = []
    for item in sorted(catalog, key=lambda item: item["id"]):
        try:
            path, _, raw = _workflow_source(item)
        except (OSError, ValueError):
            continue
        try:
            definition, roles = _compile(path, raw)
        except (OSError, ValueError):
            definition, roles = None, {}
        workers = _workers(raw)
        resolved = definition.to_dict()["workers"] if definition else {}
        nodes = []
        edges = []
        for name, spec in workers.items():
            if not isinstance(spec, dict):
                continue
            effective = resolved.get(name, spec)
            targets = spec.get("can_spawn")
            can_spawn = effective["can_spawn"] if name in resolved else [
                target for target in (targets if isinstance(targets, list) else [])
                if isinstance(target, str) and target in workers
            ]
            budget = effective.get("budget")
            role_file = roles[name][0] if name in roles else None
            nodes.append({
                "name": name,
                "role": role_file or spec.get("use") or name,
                "roleFile": role_file,
                "use": spec.get("use"),
                "description": effective.get("description", ""),
                "canSpawn": can_spawn,
                "tools": _worker_tools(effective),
                "skills": effective.get("skills", []),
                "hooks": effective.get("hooks", {}),
                "budget": budget if isinstance(budget, dict) else {},
                "contextTokens": effective.get("context_tokens"),
                "maxWorkers": spec.get("max_workers"),
                "requiresCheckReceipt": effective.get("require_check_receipt") is True,
            })
            edges.extend({"from": name, "to": child} for child in can_spawn)
        templates.append({
            "id": item["id"],
            "builtin": item.get("builtin", False),
            "name": item.get("name") or raw.get("name") or path.parent.name,
            "revisionHistory": True,
            "evaluationHistory": True,
            "version": raw.get("version", 1),
            "enabled": item.get("enabled", True),
            "draft": item.get("draft", False),
            "entry": raw.get("entry") or next(iter(workers), ""),
            "limits": raw.get("limits", {}),
            "nodes": nodes,
            "parts": raw.get("parts", {}),
            "sharedTools": model_names(raw.get("shared_tools") or []),
            "edges": edges,
        })
    return templates
