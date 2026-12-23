import json
import os
from pathlib import Path

import pytest

from forchat.heavy_node_commands import managed_install
from forchat.workspace_pnpm import WorkspaceDependencies, workspace_project_root


def manifest(root, relative, data):
    package = root / relative / "package.json"
    package.parent.mkdir(parents=True, exist_ok=True)
    package.write_text(json.dumps(data), "utf8")


def stage_runtime(scratch):
    launcher = scratch / "node_modules/.forchat-runtime/node.exe"
    launcher.parent.mkdir(parents=True)
    launcher.write_bytes(b"node")


def directory_link(target, link):
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_root_only_workspace_uses_managed_pnpm_and_keeps_frozen_inputs(tmp_path, monkeypatch):
    project = tmp_path / "project"
    manifest(project, ".", {"name": "root", "scripts": {"install": "unwanted"}})
    config = project / "pnpm-workspace.yaml"
    config.write_text("packages: [.]\nallowBuilds: {example: true}\n", "utf8")
    lock = project / "pnpm-lock.yaml"
    lock.write_text("lockfileVersion: '9.0'\nimporters:\n  .: {}\n", "utf8")
    before = lock.read_bytes()
    calls = []

    def install(tree, scratch, *, workspace, **kwargs):
        calls.append(tree)
        scratch.mkdir()
        workspace.stage(scratch)
        assert json.loads((scratch / "pnpm-workspace.yaml").read_text("utf8")) == {"packages": ["."]}
        assert json.loads((scratch / "package.json").read_text("utf8")) == {"name": "root"}
        selected = workspace.selected_packages(scratch, json.dumps([{"path": str(scratch)}]))
        stage_runtime(scratch)
        workspace.publish(scratch, selected, before)

    monkeypatch.setattr("forchat.heavy_node_commands.prepare_windows_pnpm", install)
    for _ in range(2):
        managed_install(project, tmp_path / "cache", {"--frozen-lockfile", "--offline"})
    assert calls == [project]
    assert lock.read_bytes() == before


def test_workspace_link_points_to_each_worktree_and_cannot_escape(tmp_path):
    root = tmp_path / "project"
    app = Path("apps/chat")
    lib = Path("packages/wire")
    manifest(root, ".", {"name": "root"})
    manifest(root, app, {"name": "chat", "dependencies": {"wire": "workspace:*"}})
    manifest(root, lib, {"name": "wire"})
    (root / "pnpm-workspace.yaml").write_text("packages: ['apps/*', 'packages/*']\n", "utf8")
    lock_path = root / "pnpm-lock.yaml"
    lock = ("lockfileVersion: '9.0'\nimporters:\n  .: {}\n  apps/chat:\n"
            "    dependencies:\n      wire:\n        specifier: workspace:*\n"
            "        version: link:../../packages/wire\n  packages/wire: {}\n")
    lock_path.write_text(lock, "utf8")
    inputs = WorkspaceDependencies.read(root)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    inputs.stage(scratch)
    listing = json.dumps([{"path": str(scratch / path)} for path in (Path("."), app, lib)])
    selected = inputs.selected_packages(scratch, listing)
    assert workspace_project_root(root / app, root) == root
    assert workspace_project_root(root / app, root / app) == root / app

    stage_runtime(scratch)
    linked = scratch / app / "node_modules/wire"
    linked.parent.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    directory_link(outside, linked)
    with pytest.raises(ValueError, match="超出"):
        inputs.publish(scratch, selected, inputs.lock)
    assert not (root / "node_modules").exists()
    if os.name == "nt":
        linked.rmdir()
    else:
        linked.unlink()
    directory_link(scratch / lib, linked)
    inputs.publish(scratch, selected, inputs.lock)
    assert (root / app / "node_modules/wire").resolve() == root / lib
    assert lock_path.read_bytes() == inputs.lock


def test_workspace_root_search_stops_at_the_current_worktree(tmp_path):
    (tmp_path / "pnpm-workspace.yaml").write_text("packages: ['apps/*']\n", "utf8")
    worktree = tmp_path / ".worktrees/w001"
    package = worktree / "apps/chat"
    package.mkdir(parents=True)
    (worktree / ".git").write_text("gitdir: elsewhere\n", "utf8")
    assert workspace_project_root(package, tmp_path) == package
    (worktree / "pnpm-workspace.yaml").write_text("packages: ['apps/*']\n", "utf8")
    assert workspace_project_root(package, tmp_path) == worktree
