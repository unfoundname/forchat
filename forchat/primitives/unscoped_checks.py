"""Private workspace evidence for templates using unscoped acceptance checks."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..input_snapshot import tree_sha256

_MAX_ENTRIES = 20_000
_MAX_BYTES = 256 * 1024 * 1024
_SCOPE_NEEDED = "错误：无法核验未声明范围的工作区验收。请设置 check_scope 固定检查脚本和文件，再重新验收。"


@dataclass(frozen=True)
class WorkspaceCheck:
    worker_id: str
    delivery: int
    workspace: Path
    digest: str


def _workspace_digest(workspace: Path, run_dir: Path, factory) -> str | None:
    try:
        private_run = run_dir.resolve()
        if private_run == workspace:
            return None  # Project paths cannot be distinguished from runtime paths here.
        ignored = {private_run} if private_run.is_relative_to(workspace) else set()
        exclusions = getattr(factory, "evidence_exclusions", None)
        if exclusions is not None:
            managed, container = exclusions(workspace)
            ignored.update(managed)
            if container is not None and container.is_dir() and all(child in managed for child in container.iterdir()):
                ignored.add(container)

        by_folder: dict[Path, set[str]] = {}
        for path in ignored:
            by_folder.setdefault(path.parent, set()).add(path.name)

        def ignore(folder, names):
            return by_folder.get(Path(folder), ())

        return tree_sha256(workspace, ignore=ignore, max_entries=_MAX_ENTRIES, max_bytes=_MAX_BYTES)
    except (OSError, RuntimeError, ValueError):
        return None


def capture_workspace_check(runtime, worker, workspace: Path | None) -> WorkspaceCheck | None:
    if workspace is None:  # Historical Runtime fixtures have no bound workspace.
        return None
    digest = _workspace_digest(workspace, runtime.dir, runtime.worktree_factory)
    return WorkspaceCheck(worker.id, worker.delivery, workspace, digest) if digest is not None else None


def workspace_check_problem(runtime, worker, workspace: Path | None) -> str:
    if workspace is None:
        return ""
    proof = worker.workspace_check
    if proof is None:
        return _SCOPE_NEEDED
    current = capture_workspace_check(runtime, worker, workspace)
    if current is None:
        return _SCOPE_NEEDED
    if current != proof:
        return "错误：验收后工作区内容已变化。请对当前版本重新运行 run_checks，再提交报告。"
    return ""
