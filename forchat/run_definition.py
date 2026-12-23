"""Definition-cache warmup used by RunManager."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .primitives.worker_catalog import WorkerCatalog
from .workflow_registry import WorkflowRegistry
from .workflows import WorkflowDef, WorkflowError


def resolve_definition(name: str, roots: tuple[Path, ...], catalog: WorkflowRegistry | None) -> Path | None:
    item = catalog.get(name) if catalog is not None else None
    directories = [Path(item["path"])] if item else (root / name for root in roots)
    for directory in directories:
        package = directory / "workflow.json"
        if package.is_file():
            return package
    return None


def load_definition(path: Path, *, run_snapshot: bool = False, known_tools: set[str] | None = None,
                    worker_catalog: WorkerCatalog | None = None) -> WorkflowDef:
    from .run_skills import read_skill_snapshot
    from .skills import available_skills
    from .tool_bridge import known_names

    snapshot = read_skill_snapshot(path.parent) if run_snapshot else None
    skills = (set(snapshot) if snapshot is not None else
              {name: skill.required_tools for name, skill in available_skills(path.parent).items()})
    return WorkflowDef.load(
        path,
        known_tools=known_names() if known_tools is None else known_tools,
        known_skills=skills,
        worker_catalog=worker_catalog,
    )


def cached_definition(cache: dict[str, tuple[int, int, Any]], package: Path) -> WorkflowDef:
    stat = package.stat()
    key = str(package)
    previous = cache.get(key)
    if previous is not None and previous[:2] == (stat.st_mtime_ns, stat.st_size):
        return previous[2]
    definition = load_definition(package)
    # A mounted skill can change its tool requirements without changing workflow.json.
    if not any(template.skills for template in definition.workers.values()):
        cache[key] = (stat.st_mtime_ns, stat.st_size, definition)
    return definition


def prewarm_definition(cache: dict[str, tuple[int, int, Any]], root: Path, name: str) -> None:
    package = root / name / "workflow.json"
    try:
        cached_definition(cache, package)
    except (OSError, WorkflowError):
        return
