"""Validate declared worker subgraphs using the normal workflow dependencies."""
from __future__ import annotations

from typing import TYPE_CHECKING

from ..primitives.authoring import SAFE_ID
from ..primitives.hooks import is_spawn

if TYPE_CHECKING:
    from .definition import WorkerTemplate


def part_workers(workers: dict[str, WorkerTemplate], entry: str) -> dict[str, WorkerTemplate]:
    pending = [entry]
    reachable: set[str] = set()
    while pending:
        name = pending.pop()
        if name in reachable:
            continue
        reachable.add(name)
        worker = workers[name]
        pending.extend(worker.can_spawn)
        # Hooks may spawn a worker outside the explicit spawn tool allowlist.
        pending.extend(hook["spawn"] for hooks in worker.hooks.values() for hook in hooks if is_spawn(hook))
    return {name: worker for name, worker in workers.items() if name in reachable}


def read_workflow_parts(raw: object, workers: dict[str, WorkerTemplate], full_entry: str) -> dict[str, dict[str, str]]:
    if not isinstance(raw, dict):
        raise ValueError("parts 必须是对象")
    parts = {}
    for part_id, spec in raw.items():
        if not isinstance(part_id, str) or not SAFE_ID.fullmatch(part_id):
            raise ValueError("parts 的分支 ID 必须为有效标识")
        if not isinstance(spec, dict) or set(spec) != {"name", "entry"}:
            raise ValueError(f"parts.{part_id} 必须包含 name 和 entry")
        title, entry = spec["name"], spec["entry"]
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"parts.{part_id}.name 必须是非空字符串")
        if not isinstance(entry, str) or entry not in workers:
            raise ValueError(f"parts.{part_id}.entry 指向不存在的模板：{entry}")
        if workers[entry].require_check_receipt:
            raise ValueError(f"parts.{part_id}.entry 不能要求派发验收回执")
        if "report" not in workers[entry].tools:
            raise ValueError(f"parts.{part_id}.entry 必须授权 report")
        if full_entry in part_workers(workers, entry):
            raise ValueError(f"parts.{part_id} 不能调用完整工作流入口：{full_entry}")
        parts[part_id] = {"name": title.strip(), "entry": entry}
    return parts
