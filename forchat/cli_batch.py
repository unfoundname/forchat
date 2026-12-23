"""Local entry point for running a frozen project batch."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from .run_batch import RunBatch


def handle_batch(values: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="forchat --batch")
    commands = parser.add_subparsers(dest="operation", required=True)
    submit = commands.add_parser("submit", help="submit a version-pinned project list and wait for delivery")
    submit.add_argument("manifest", type=Path)
    submit.add_argument("--sha256", required=True, help="SHA-256 of the manifest bytes")
    submit.add_argument("--jobs", type=int, default=2, help="maximum concurrently running projects")
    status = commands.add_parser("status", help="read saved project runs and delivery states")
    status.add_argument("batch_id")
    retry = commands.add_parser("retry", help="retry just one unsuccessful project with its original inputs")
    retry.add_argument("batch_id")
    retry.add_argument("project_id")
    args = parser.parse_args(values)
    jobs = getattr(args, "jobs", 1)
    if jobs < 1:
        parser.error("--jobs must be positive")

    from .mcp_bridge import close_all, connect_from_config
    from .server import _default_manager
    from .settings_store import SettingsStore

    if args.operation != "status":
        SettingsStore()
        connect_from_config()
    batch = RunBatch(_default_manager(max_active_runs=jobs, max_runs_per_workflow=jobs))
    try:
        if args.operation == "status":
            print(json.dumps(batch.status(args.batch_id), ensure_ascii=False, indent=2))
            return 0
        if args.operation == "submit":
            result = batch.submit(args.manifest, expected_sha256=args.sha256)
        else:
            result = batch.retry(args.batch_id, args.project_id)
        print(f"[batch] {result['id']}", flush=True)
        selected = args.project_id if args.operation == "retry" else None
        result = _wait(batch, result, selected)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if all(item["status"] == "done" for item in _projects(result, selected)) else 1
    except (OSError, ValueError) as exc:
        print(f"[batch] {exc}")
        return 2
    finally:
        if args.operation != "status":
            close_all()


def _projects(result: dict, selected: str | None) -> list[dict]:
    return [item for item in result["projects"] if selected is None or item["id"] == selected]


def _wait(batch: RunBatch, result: dict, selected: str | None) -> dict:
    while any(item["status"] in ("pending", "submitting", "queued", "running", "paused")
              for item in _projects(result, selected)):
        time.sleep(1)
        result = batch.status(result["id"])
    return result
