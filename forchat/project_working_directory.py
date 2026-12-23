"""Resolve the execution directory of an explicitly bound local project."""
from __future__ import annotations

import json
import shutil
import sys
from contextlib import contextmanager, suppress
from pathlib import Path
from subprocess import SubprocessError

from .app_paths import app_data_dir
from .atomic_file import ordinary_project_directory, write_atomic_text
from .input_snapshot import tree_manifest
from .primitives.store import EventLog, execution_lock
from .project_input import git_project_root
from .project_state import read_project_state
from .workflow_package import SAFE_ID
from .workflows.workflow_gates import uses_implementation_worktrees
from .worktree import GitWorktreeFactory

WORKSPACE_BINDING = "project-workspace.json"


def validate_local_project(source: Path) -> None:
    """Never issue a writable Worker scope over the application or its private state."""
    source = source.resolve()
    if getattr(sys, "frozen", False):
        install = Path(sys.executable).resolve().parent
        if install.parent.name.lower() == "resources":
            install = install.parent.parent
    else:
        install = Path(__file__).resolve().parents[1]
    data = app_data_dir()
    private = [install, *(data / name for name in (".runs", ".sessions", ".triggers", "runtime", "settings.json"))]
    if any(source.is_relative_to(folder) or folder.is_relative_to(source) for folder in private):
        raise ValueError("项目目录与 ForChat 程序或私有数据重叠。请绑定单独的开发项目目录。")


def read_workspace_binding(run_dir: Path) -> dict | None:
    marker = run_dir / WORKSPACE_BINDING
    if not marker.exists() and not marker.is_symlink():
        return None
    if marker.resolve() != marker.absolute():
        raise ValueError("运行的项目归属文件不能经过链接")
    record = json.loads(marker.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise ValueError("无效的运行项目归属")
    return record


def latest_phase_finished(events):
    finished=False
    for event in events:
        if event["type"] in ("run_finished","run_resumed"):
            finished=event["type"]=="run_finished"
    return finished


def resolve_working_directory(run_dir: Path, *, project_store: Path | None = None) -> Path | None:
    record = read_workspace_binding(run_dir)
    if record is None or record.get("mode") == "snapshot":
        return None
    if latest_phase_finished(EventLog.iter_existing(run_dir)):
        raise ValueError("本轮项目任务已结束，请从项目发起新任务或基于历史版本继续")
    project_id = record.get("project_id")
    if not isinstance(project_id, str) or not SAFE_ID.fullmatch(project_id):
        raise ValueError("无效的运行项目归属")
    store = project_store or run_dir.parent.parent / ".sessions" / "project-tasks"
    binding = store / project_id / "binding.json"
    if not binding.is_file() or binding.resolve() != binding.absolute():
        raise ValueError("项目工作目录绑定已丢失")
    state = read_project_state(binding)
    if not isinstance(state, dict) or state.get("active_run_id") != run_dir.name:
        raise ValueError("这轮任务已不再占用项目工作目录；请从项目启动新任务")
    source = state.get("source")
    if not isinstance(source, str):
        raise ValueError("项目没有有效的目录绑定")
    path = Path(source)
    if not path.is_absolute() or path == path.parent or not path.is_dir() or path.resolve() != path:
        raise ValueError("原项目工作目录不再可用")
    validate_local_project(path)
    return path


def project_worktrees_root(source: Path, run_id: str) -> Path:
    if not SAFE_ID.fullmatch(run_id):
        raise ValueError("运行编号不能用作项目工作树目录")
    if not source.is_absolute() or source == source.parent or source.resolve() != source or not source.is_dir():
        raise ValueError("工作树需要绑定有效的本地项目目录")
    relative = Path(".worktrees") / run_id
    for part in (relative.parent, relative):
        path = source / part
        if (path.exists() or path.is_symlink()) and ordinary_project_directory(source, part) is None:
            raise ValueError(f"项目工作树目录必须是普通目录：{part}")
    return source / relative


def resolve_snapshot_workspace(run_dir: Path) -> Path | None:
    record = read_workspace_binding(run_dir)
    if record is None or record.get("mode") != "snapshot":
        return None
    source = record.get("source")
    if not isinstance(source, str):
        raise ValueError("运行的项目工作树缺少源目录绑定")
    project = Path(source)
    root = project_worktrees_root(project, run_dir.name)
    relative = root.relative_to(project) / "workspace"
    try:
        workspace = ordinary_project_directory(project, relative)
    except FileNotFoundError:
        workspace = None
    if workspace is None:
        raise ValueError("原项目工作树不再可用")
    return workspace


@contextmanager
def prepare_project_snapshot(source: Path, run_id: str):
    root = project_worktrees_root(source, run_id)
    root.mkdir(parents=True)
    try:
        yield root / "workspace"
    except BaseException:
        relative = root.relative_to(source)
        with suppress(FileNotFoundError):
            if ordinary_project_directory(source, relative) == root:
                shutil.rmtree(root)
        raise


def worktree_mode(workflow, requested: bool | None = None, *, default: bool = False) -> bool:
    """Respect an explicit mode, or derive it from the run context and selected templates."""
    if requested is None:
        return default or workflow.name == "heavy" or uses_implementation_worktrees(workflow)
    if not requested and uses_implementation_worktrees(workflow, recursive=True):
        raise ValueError("递归派发需要独立的 Git 工作树，不能关闭 worktrees。")
    return requested


def require_worktree_origin(workflow, source: Path) -> None:
    """Recursive assignments must never fall back to the caller's repository or a shared folder."""
    if not uses_implementation_worktrees(workflow, recursive=True):
        return
    if git_project_root(source) is None:
        raise ValueError("递归派发需要 Git 起点。请使用空目录、已有提交的 Git 项目或项目快照。")
    try:
        GitWorktreeFactory.revision(source)
    except (OSError, RuntimeError, SubprocessError) as exc:
        raise ValueError(f"无法读取递归派发的 Git 起点，项目须有可用的 HEAD 提交。{exc}") from exc


def pin_handoff_files(run_dir: Path, seed: Path) -> None:
    """Remember exactly which task inputs the host will publish in this live checkout."""
    folder = seed / "forchat-input"
    if folder.is_dir():
        files = {f"forchat-input/{name}": digest for name, digest in tree_manifest(folder) if digest}
        if files:
            record = read_workspace_binding(run_dir)
            write_atomic_text(run_dir / WORKSPACE_BINDING, json.dumps({**record, "handoff": files}))


def live_worktree_factory(source: Path, run_dir: Path, shared: bool, enabled: bool):
    if enabled and git_project_root(source):
        binding = read_workspace_binding(run_dir) or {}
        handoff = binding.get("handoff", {})
        if not isinstance(handoff, dict):
            raise ValueError("无效的项目交接文件清单")
        return GitWorktreeFactory(source, project_worktrees_root(source, run_dir.name), tuple(handoff.items()))
    return None


def snapshot_worktree_factory(workflow, root: Path, *, seeded: bool) -> GitWorktreeFactory | None:
    marker = root / ".git"
    if not marker.is_dir() or marker.resolve() != marker:
        if seeded or uses_implementation_worktrees(workflow, recursive=True):
            raise ValueError("运行的 Git 起点已丢失，无法继续原有工作树")
        return None
    require_worktree_origin(workflow, root)
    return GitWorktreeFactory(root, root / ".worktrees")


@contextmanager
def claim_project_directory(directory: Path, source: Path):
    """Serialize reservation of equal or nested roots across projects and server processes."""
    store = directory.parent
    with execution_lock(store, filename="working-directory.lock", blocking=True):
        for binding in store.glob("*/binding.json"):
            if binding.parent == directory:
                continue
            state = json.loads(binding.read_text(encoding="utf-8"))
            if not state.get("active_run_id") or (state.get("active_base") or {}).get("base_mode") != "working-directory":
                continue
            other = Path(state["source"]).resolve()
            if source.is_relative_to(other) or other.is_relative_to(source):
                raise ValueError("已有项目任务正在使用这个工作目录或其上、下级目录")
        yield
