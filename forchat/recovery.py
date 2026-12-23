"""Recover runs that were interrupted before writing run_finished."""
from __future__ import annotations

import os
import sys
import time
import json
from pathlib import Path

from .app_paths import app_runs_dir
from .exec import spawn
from .primitives import EventLog
from .primitives.store import execution_lock_held
from .primitives.worker_events import project_worker_events
from .runs import is_history_only, run_directories


def _managed_check(path):
    if is_history_only(path) or not (path / "frontend-acceptance.json").is_file():
        return False
    try:
        return json.loads((path / "workflow.json").read_text("utf8")).get("entry") == "frontend_recheck"
    except (OSError, ValueError):
        return False


def _interrupted_check(events, *, updated_host=False):
    started = paused = stopped = finished = False
    for event in events:
        kind = event["type"]
        if kind == "run_resumed":
            finished = paused = stopped = False
        elif kind == "worker_created":
            started = True
        elif kind in ("pause_requested", "resume_requested"):
            paused = kind == "pause_requested"
        elif kind == "stop_all_requested":
            stopped = True
        elif kind == "run_finished":
            finished = not (updated_host and event.get("status") == "failed")
    return started and not (paused or stopped or finished)


def recover_frontend_checks(manager):
    """Reattach a new host to interrupted, journalled candidate checks via its normal run manager."""
    resumed = []
    for path in run_directories(manager.runs_root):
        if not _managed_check(path) or execution_lock_held(path) is not False:
            continue
        try:
            updated_host = False
            fault = path / "frontend-host-failure.json"
            if fault.is_file():
                from .frontend_candidate import verifier_build
                previous = json.loads(fault.read_text("utf8")).get("build")
                updated_host = bool(previous and previous != verifier_build())
            if _interrupted_check(EventLog.iter_existing(path), updated_host=updated_host) and manager.resume(path.name):
                resumed.append(path.name)
        except (RuntimeError,ValueError,OSError) as exc:
            print(f"[recovery] {path.name}: {exc}",file=sys.stderr)
    return resumed


def recent_unfinished(runs_root: Path | None = None, recent_seconds: float = 3600) -> list[Path]:
    cutoff = time.time() - max(60.0, recent_seconds)
    result = []
    for run_dir in run_directories(app_runs_dir() if runs_root is None else runs_root):
        if is_history_only(run_dir) or not (run_dir / "workflow.json").is_file() or execution_lock_held(run_dir) is True:
            continue
        try:
            paths = EventLog.segment_paths(run_dir)
            state = run_dir / "state.json"
            if state.is_file():
                paths.append(state)
            stamp = max((path.stat().st_mtime for path in paths), default=0)
        except OSError:
            continue
        if stamp >= cutoff and project_worker_events(EventLog.iter_existing(run_dir)).finished is None:
            result.append(run_dir)
    return result


def resume_active(
    runs_root: Path | None = None,
    recent_seconds: float = 3600,
    dry_run: bool = False,
) -> list[Path]:
    runs = recent_unfinished(runs_root, recent_seconds)
    if dry_run:
        for run_dir in runs:
            print(f"[resume-active] would resume {run_dir.name}")
        return runs
    root = Path(__file__).resolve().parent.parent
    runs = [path for path in runs if not _managed_check(path)]
    for run_dir in runs:
        print(f"[resume-active] resuming {run_dir.name}")
        spawn(
            [sys.executable, "-m", "forchat", "--resume", str(run_dir),
             "从上次中断继续推进；先读 plan/state，不要重复已完成的阶段"],
            cwd=root,
            env=os.environ.copy(),
            stdout=None,
            stderr=None,
        )
    return runs


def handle_command(args: list[str]) -> int:
    recent = 3600.0
    if "--recent" in args:
        try:
            recent = float(args[args.index("--recent") + 1]) * 60
        except (ValueError, IndexError):
            print("--recent 需要分钟数")
            return 2
    resumed = resume_active(recent_seconds=recent, dry_run="--dry-run" in args)
    print(f"[resume-active] {len(resumed)} run(s)")
    return 0
