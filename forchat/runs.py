"""运行目录的保留策略：按"最近 N 次"和"最老 N 天"清理 `.runs/`。

默认 dry-run，只有显式 `--yes` 才真的删除——删运行记录不可逆。
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from .primitives.store import EventLog, execution_lock_held


_RUN_MARKERS = {
    "run_started", "run_resumed", "run_finished", "worker_created", "worker_started", "worker_done",
}
ACTIVE_EXECUTOR_STATUSES = frozenset({"queued", "paused", "running", "external"})
HISTORY_ONLY_MARKER = ".history-only"
HISTORY_ONLY_MESSAGE = "此运行已归档为历史记录，仅供查看。"


def is_history_only(path: Path) -> bool:
    return (path / HISTORY_ONLY_MARKER).is_file()


def run_finish_is_current(finished: bool, executor: str | None) -> bool:
    """A queued or executing continuation may still follow the last recorded finish."""
    return finished and executor not in ACTIVE_EXECUTOR_STATUSES and executor != "cancelled"


def observed_executor_status(executor: str, finished: bool) -> str:
    return "finished" if run_finish_is_current(finished, executor) else executor


def detached_executor_status(path: Path) -> str:
    if is_history_only(path):
        return "interrupted"
    held = execution_lock_held(path)
    return "unknown" if held is None else "external" if held else "interrupted"


def is_run_directory(path: Path, *, registered: bool = False) -> bool:
    """Recognize a real journal or a run already registered with the scheduler."""
    try:
        if not path.is_dir() or path.resolve() != path.parent.resolve() / path.name:
            return False
        return registered or any(
            isinstance(kind := event.get("type"), str) and kind in _RUN_MARKERS
            for event in EventLog.iter_existing(path)
        ) or ((path / "workflow.json").is_file() and execution_lock_held(path) is True)
    except (OSError, RuntimeError):
        return False


def run_directories(root: Path, registered: set[str] | None = None) -> list[Path]:
    """List runs in recent-first order without creating journals or locks."""
    if not root.is_dir():
        return []
    registered = registered or set()
    runs = []
    for path in root.iterdir():
        known = path.name in registered
        if (known or not path.name.startswith(".")) and is_run_directory(path, registered=known):
            try:
                runs.append((path.stat().st_mtime_ns, path))
            except FileNotFoundError:
                continue
    runs.sort(reverse=True)
    return [path for _, path in runs]


def plan_prune(
    runs_root: Path, keep_last: int = 20, older_than_days: float | None = None
) -> list[Path]:
    """返回应删除的运行目录列表（不执行删除）。"""
    if not runs_root.is_dir():
        return []
    runs = [p for p in runs_root.iterdir() if p.is_dir() and not p.name.startswith(".")]
    runs.sort(key=lambda p: p.stat().st_mtime, reverse=True)

    victims: list[Path] = []
    if keep_last >= 0:
        victims.extend(runs[keep_last:])
    if older_than_days is not None:
        cutoff = time.time() - older_than_days * 86400
        victims.extend(p for p in runs if p.stat().st_mtime < cutoff)
    return sorted(set(victims))


def prune(
    runs_root: Path,
    keep_last: int = 20,
    older_than_days: float | None = None,
    dry_run: bool = True,
) -> tuple[list[Path], int]:
    """删除计划中的运行目录，返回 (被删列表, 释放字节数)。"""
    victims = plan_prune(runs_root, keep_last, older_than_days)
    freed = 0
    for path in victims:
        freed += sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
        if not dry_run:
            shutil.rmtree(path, ignore_errors=True)
    return victims, freed


def plan_compacted_cleanup(
    runs_root: Path, keep_latest: int = 3, older_than_days: float | None = None
) -> list[Path]:
    """compact 归档的清理计划：每个 worker 只留最近 keep_latest 份。

    给前端"归档管理"面板用：先拿计划，再由用户确认执行。
    """
    if not runs_root.is_dir():
        return []
    victims: list[Path] = []
    for folder in runs_root.glob("*/compacted"):
        groups: dict[str, list[Path]] = {}
        for path in sorted(folder.glob("*.json")):
            key = path.name.rsplit("-", 2)[0]     # n002-coder-001.json -> n002-coder
            groups.setdefault(key, []).append(path)
        for files in groups.values():
            if keep_latest > 0:
                victims.extend(files[:-keep_latest])
            else:
                victims.extend(files)
    if older_than_days is not None:
        cutoff = time.time() - older_than_days * 86400
        victims.extend(
            p for p in runs_root.glob("*/compacted/*.json") if p.stat().st_mtime < cutoff
        )
    return sorted(set(victims))


def cleanup_compacted(
    runs_root: Path,
    keep_latest: int = 3,
    older_than_days: float | None = None,
    dry_run: bool = True,
) -> tuple[list[Path], int]:
    """删除计划中的 compact 归档，返回 (被删列表, 释放字节数)。"""
    victims = plan_compacted_cleanup(runs_root, keep_latest, older_than_days)
    freed = 0
    for path in victims:
        try:
            freed += path.stat().st_size
        except OSError:
            continue
        if not dry_run:
            path.unlink(missing_ok=True)
    return victims, freed
