"""Keep a self-contained workflow snapshot beside a run's event stream."""
from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from .app_paths import app_runs_dir
from .atomic_file import native_path, write_atomic_text
from .input_snapshot import freeze_input_tree
from .project_input import freeze_project, input_filter
from .project_working_directory import WORKSPACE_BINDING, prepare_project_snapshot
from .run_skills import SkillSnapshot, write_skill_snapshot
from .worktree import initialize_snapshot_repository


def cli_runs_root(project: Path | None) -> Path:
    root = app_runs_dir()
    if project is not None:
        selected = project.expanduser().resolve()
        if root.is_relative_to(selected) or selected.is_relative_to(root):
            raise ValueError("项目目录与 ForChat 运行目录重叠，请另选项目目录。")
    return root


def snapshot_workflow(package: Path, run_dir: Path, *, seed: Path | None = None,
                      full_package: bool = False, frozen_definition: dict | None = None,
                      git_workspace: bool = False, skill_snapshot: SkillSnapshot | None = None,
                      live_project_id: str | None = None, prepare_live: Callable[[Path], None] | None = None,
                      project_dir: Path | None = None) -> None:
    if project_dir is not None and (seed is None or live_project_id is not None):
        raise ValueError("项目快照须从用户选定的项目目录启动")
    project_snapshot = prepare_project_snapshot(project_dir, run_dir.name) if project_dir else nullcontext()
    if full_package or seed is not None or git_workspace or skill_snapshot is not None:
        if run_dir.exists():
            raise FileExistsError(run_dir)
        run_dir.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".prepare-", dir=run_dir.parent) as temporary, project_snapshot as checkout:
            stage = Path(temporary) / run_dir.name
            workspace = checkout or stage / "workspace"
            if full_package:
                # CLI resume can need companion files, including instructions outside prompts/.
                folder = package.resolve().parent
                same_project = seed is not None and folder == seed.expanduser().resolve()
                ignore = input_filter(folder, use_git=same_project, omit_workspace=seed is not None)
                freeze_input_tree(folder, stage, ignore=ignore)
                definition = stage / package.name
                if not definition.is_file():
                    raise ValueError("项目的快照规则排除了指定的工作流文件。")
                if package.name != "workflow.json":
                    shutil.copy2(definition, stage / "workflow.json")
                if frozen_definition is not None:
                    write_atomic_text(stage / "workflow.json", json.dumps(frozen_definition, ensure_ascii=False, indent=2))
                if seed is not None:
                    freeze_project(seed, workspace)
                else:
                    workspace.mkdir(exist_ok=True)
            else:
                _copy_definition(package, stage, frozen_definition)
                if seed is not None:
                    # The temporary staging prefix can push valid attachment names past MAX_PATH.
                    shutil.copytree(native_path(seed), native_path(workspace))
            if git_workspace:
                workspace.mkdir(exist_ok=True)
                initialize_snapshot_repository(workspace)
            if skill_snapshot is not None:
                write_skill_snapshot(stage, skill_snapshot)
            if live_project_id is not None:
                record = {"project_id": live_project_id, "mode": "live"}
                write_atomic_text(stage / WORKSPACE_BINDING, json.dumps(record))
            if checkout is not None:
                write_atomic_text(stage / WORKSPACE_BINDING, json.dumps({"source": str(project_dir), "mode": "snapshot"}))
            if prepare_live is not None:
                prepare_live(stage)
            stage.rename(run_dir)
        return
    _copy_definition(package, run_dir, frozen_definition)


def _copy_definition(package: Path, run_dir: Path, frozen_definition: dict | None) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    if frozen_definition is not None:
        write_atomic_text(run_dir / "workflow.json", json.dumps(frozen_definition, ensure_ascii=False, indent=2))
    else:
        shutil.copy2(native_path(package), native_path(run_dir / "workflow.json"))
    prompts = package.parent / "prompts"
    if prompts.is_dir():
        shutil.copytree(native_path(prompts), native_path(run_dir / "prompts"))
