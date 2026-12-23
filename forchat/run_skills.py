"""Keep the effective Skill text with the run that selected it."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path

from .atomic_file import write_atomic_bytes, write_atomic_text
from .workflows import WorkflowDef, WorkflowError

SKILL_LOCK = "skills.lock.json"
SkillSnapshot = dict[str, dict[str, str]]
SkillLoader = Callable[[str], str | None]


def _digest(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def capture_skills(definition: WorkflowDef, loader: SkillLoader) -> SkillSnapshot:
    names = {name for worker in definition.workers.values() for name in worker.skills}
    snapshot = {}
    for name in sorted(names):
        body = loader(name)
        if not isinstance(body, str):
            raise WorkflowError(f"无法冻结工作流引用的技能：{name}")
        snapshot[name] = {"body": body, "sha256": _digest(body)}
    return snapshot


def write_skill_snapshot(directory: Path, snapshot: SkillSnapshot) -> str:
    data = json.dumps({"version": 1, "skills": snapshot}, ensure_ascii=False, indent=2).encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    write_atomic_bytes(directory / SKILL_LOCK, data)
    # This receipt also distinguishes a lost lock from runs created before snapshots.
    write_atomic_text(directory / (SKILL_LOCK + ".sha256"), digest)
    return digest


def read_skill_snapshot(directory: Path, *, expected_sha256: str | None = None) -> SkillSnapshot | None:
    path = directory / SKILL_LOCK
    receipt = directory / (SKILL_LOCK + ".sha256")
    try:
        if path.is_symlink() or receipt.is_symlink():
            raise ValueError("unexpected link")
        if not receipt.exists() and not path.exists() and expected_sha256 is None:
            return None
        recorded = receipt.read_text(encoding="ascii")
        payload = path.read_bytes()
        if (hashlib.sha256(payload).hexdigest() != recorded
                or expected_sha256 is not None and expected_sha256 != recorded):
            raise ValueError("snapshot digest mismatch")
        data = json.loads(payload.decode("utf-8"))
        if type(data.get("version")) is not int or data["version"] != 1 or not isinstance(data["skills"], dict):
            raise ValueError("unknown snapshot format")
        for item in data["skills"].values():
            if not isinstance(item["body"], str) or _digest(item["body"]) != item["sha256"]:
                raise ValueError("skill digest mismatch")
        return data["skills"]
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        raise WorkflowError("运行的技能快照无法校验") from exc


def frozen_skill_loader(directory: Path, fallback: SkillLoader | None) -> SkillLoader | None:
    snapshot = read_skill_snapshot(directory)
    if snapshot is None:
        return fallback
    return {name: row["body"] for name, row in snapshot.items()}.get
