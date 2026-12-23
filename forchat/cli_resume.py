"""Parse launch and continuation arguments without introducing another executor."""
from __future__ import annotations

import argparse
from pathlib import Path


def launch_arguments(values, default_workflow):
    parser = argparse.ArgumentParser(prog="forchat", allow_abbrev=False)
    parser.add_argument("--workflow", type=Path, default=default_workflow)
    parser.add_argument("--project-dir", type=Path)
    parser.add_argument("--part", help="只运行工作流声明的指定分支")
    parser.add_argument("--verify-only", action="store_true", help="完整 Heavy 仅交付独立验收通过的源码")
    parser.add_argument("goal", nargs=argparse.REMAINDER)
    return parser.parse_args(values)


def execution_paths(workflow, run_dir):
    """Reattach a project run to its reserved directory; legacy runs keep their private tree."""
    import os

    from .primitives import EventLog, RunWorkspace
    from .project_candidate import freeze_project_candidate
    from .project_working_directory import (
        live_worktree_factory,
        project_worktrees_root,
        read_workspace_binding,
        require_worktree_origin,
        resolve_snapshot_workspace,
        resolve_working_directory,
        snapshot_worktree_factory,
        worktree_mode,
    )

    run_dir = run_dir.resolve()
    source = resolve_working_directory(run_dir)
    limits = {}
    for event in EventLog.iter_existing(run_dir):
        if event.get("type") == "run_resource_limits":
            limits = event
    requested = limits.get("worktrees")
    if source is not None:
        record = read_workspace_binding(run_dir)
        private = (project_worktrees_root(source, run_dir.name) if record.get("mode") == "live"
                   else run_dir / "workers-workspace")
        workspace = RunWorkspace(root=source, private_workers_root=private)
        enabled = worktree_mode(workflow, requested, default=os.environ.get("FORCHAT_WORKTREES") == "1")
        require_worktree_origin(workflow, source)
        factory = live_worktree_factory(source, run_dir, workflow.limits.get("shared_workspace", True), enabled)
        return workspace, factory, freeze_project_candidate
    checkout = resolve_snapshot_workspace(run_dir)
    root = checkout or run_dir / "workspace"
    enabled = worktree_mode(workflow, requested, default=checkout is not None)
    factory = (snapshot_worktree_factory(workflow, root, seeded=bool(limits.get("seeded_worktrees")))
               if enabled else None)
    if checkout is not None:
        workspace = RunWorkspace(root=checkout, private_workers_root=checkout / ".worktrees")
    else:
        workspace = RunWorkspace.at(root) if root.is_dir() else None
    return workspace, factory, None


def arguments(values):
    parser = argparse.ArgumentParser(prog="forchat --resume")
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("goal", nargs="?")
    parser.add_argument("--additional-tokens", type=int, default=0)
    parser.add_argument("--wall-seconds", type=float)
    parser.add_argument("--until-complete", action="store_true")
    parser.add_argument("--round-limit", action="append", default=[], metavar="TEMPLATE=COUNT")
    args = parser.parse_args(values)
    options = dict(additional_tokens=args.additional_tokens, wall_seconds=args.wall_seconds,
                   until_complete=args.until_complete)
    limits = {}
    for item in args.round_limit:
        name, sep, value = item.partition("=")
        if not sep or not name.strip() or not value.isdecimal() or int(value) < 1 or name in limits:
            parser.error("--round-limit requires a unique TEMPLATE=positive_integer")
        limits[name] = int(value)
    if limits:
        options["round_limits"] = limits
    return args.run_dir, args.goal, options
