"""One workspace-bound output path for visual tools and their evidence."""
from __future__ import annotations

import time
import uuid
from pathlib import Path

from ..atomic_file import native_path
from ..isolation import resolve_path, visual_worktree
from ..workspace_scan import protected_path_problem


def image_output(prefix: str, *, name: str = "", output: str = "", suffix: str = "png",
                 screenshots_only: bool = False) -> Path:
    root = visual_worktree()
    if root is None:
        root = Path.cwd().resolve()
        if root.is_relative_to(Path(__file__).resolve().parents[2]):
            raise ValueError("尚未绑定项目工作树，无法保存截图。请先选择项目目录。")
    root = root.resolve()
    if output:
        target = resolve_path(output)
    else:
        filename = name.strip() or f"{prefix}-{int(time.time())}-{uuid.uuid4().hex[:12]}.{suffix}"
        if Path(filename).name != filename or filename in {".", ".."}:
            raise ValueError("name 必须是文件名；指定路径时请用 output。")
        if not Path(filename).suffix:
            filename = f"{filename}.{suffix}"
        target = (root / ".screenshots" / filename).resolve()
    if not target.is_relative_to(root) or target == root:
        raise ValueError("output 必须位于当前 Worker 工作树内")
    if screenshots_only and not target.is_relative_to(root / ".screenshots"):
        raise ValueError("分步截图必须位于本工作树的 .screenshots/ 内")
    if problem := protected_path_problem(target):
        raise ValueError(problem)
    Path(native_path(target.parent)).mkdir(parents=True, exist_ok=True)
    return target


def image_result(target: Path) -> str:
    root = visual_worktree() or Path.cwd()
    relative = target.relative_to(root.resolve()).as_posix()
    return f"图片路径：{relative} @@IMAGE:{target}@@"
