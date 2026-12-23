"""Resuming a bound project uses the same source and ownership as the desktop runtime."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from forchat.cli_resume import execution_paths
from forchat.project_working_directory import WORKSPACE_BINDING
from forchat.worktree import initialize_snapshot_repository


@pytest.mark.parametrize("mode", [None, "live"])
def test_cli_resume_project_keeps_user_files_and_rejects_released_binding(tmp_path, mode):
    source = tmp_path / "actual project"
    source.mkdir()
    (source / "user.txt").write_text("pending edit", encoding="utf-8")
    run = tmp_path / ".runs" / "project-maintenance-example"
    run.mkdir(parents=True)
    marker = {"project_id": "sample"}
    if mode is not None:
        marker["mode"] = mode
    (run / WORKSPACE_BINDING).write_text(json.dumps(marker), encoding="utf-8")
    record = tmp_path / ".sessions" / "project-tasks" / "sample" / "binding.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"source": str(source), "active_run_id": run.name}), encoding="utf-8")
    definition = SimpleNamespace(name="heavy", limits={"shared_workspace": True})
    workspace, factory, freeze = execution_paths(definition, run)
    assert workspace.root == source and factory is None and callable(freeze)
    worker_dir = workspace.worker_dir("isolated")
    expected = source / ".worktrees" / run.name if mode == "live" else run / "workers-workspace"
    assert worker_dir == expected / "isolated"
    workspace.cleanup()
    assert (source / "user.txt").read_text(encoding="utf-8") == "pending edit"
    record.write_text(json.dumps({"source": str(source), "active_run_id": None}), encoding="utf-8")
    with pytest.raises(ValueError):
        execution_paths(definition, run)
    # A crash after run_finished can leave the reservation in binding.json.
    record.write_text(json.dumps({"source": str(source), "active_run_id": run.name}), encoding="utf-8")
    (run / "events.jsonl").write_text('{"type":"run_finished","status":"failed"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="已结束"):
        execution_paths(definition, run)


def test_cli_resume_relative_heavy_run_uses_absolute_workspace_and_worktrees(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    relative = Path(".runs/heavy-private-run")
    source = tmp_path / relative / "workspace"
    source.mkdir(parents=True)
    (source / "candidate.txt").write_text("ready", encoding="utf-8")
    initialize_snapshot_repository(source)
    definition = SimpleNamespace(name="heavy", limits={"shared_workspace": True})

    workspace, factory, finalizer = execution_paths(definition, relative)

    assert workspace.root == source.resolve()
    assert factory.target_root == (source / ".worktrees").resolve()
    assert finalizer is None
    checkout = factory.target_root / "review"
    factory.ensure_slice(checkout, source)
    assert (checkout / "candidate.txt").read_text(encoding="utf-8") == "ready"
