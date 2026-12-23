"""Install prepared task inputs into a project's working directory without replacing user files."""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile

from .atomic_file import open_resolved_file
from .project_input import ordinary_project_directory, ordinary_project_file, relative_project_file


def _directory(root: Path, relative: Path, *, create: bool = False) -> None:
    for part in (*reversed(relative.parents), relative):
        folder = root / part
        if not os.path.lexists(folder):
            if not create:
                return
            folder.mkdir(exist_ok=True)
        if ordinary_project_directory(root, part) is None:
            raise ValueError(f"任务交接目录不是普通目录：{folder}")


def _already_installed(handoff: Path, project: Path, relative: Path) -> bool:
    if not os.path.lexists(project / relative):
        return False
    if ordinary_project_file(project, relative) is None:
        raise ValueError(f"已有项目文件不是普通文件：{relative}")
    with open_resolved_file(lambda: ordinary_project_file(project, relative)) as (_, existing, _):
        with open_resolved_file(lambda: ordinary_project_file(handoff, relative)) as (_, expected, _):
            while True:
                old = existing.read(128 * 1024)
                if old != expected.read(128 * 1024):
                    raise ValueError(f"已有项目文件与本轮交接输入冲突：{relative}")
                if not old:
                    return True


def install_project_handoff(handoff: Path, project: Path) -> None:
    """Copy only the contents of the task's private handoff staging directory.

    The usual inputs are a brief and its attachments. Check the entire proposed
    set for conflicts before creating anything. Completed files can be reused
    after an interruption; publication never overwrites a concurrently created file.
    """
    for directory in (project, handoff):
        if ordinary_project_directory(directory, Path(".")) is None:
            raise ValueError(f"任务目录须为普通目录：{directory}")

    def unreadable(error: OSError):
        raise error

    pending = []
    for folder, subdirs, files in os.walk(handoff, onerror=unreadable):
        parent = Path(folder).relative_to(handoff)
        for name in (*subdirs, *files):
            relative = parent / name
            if relative_project_file(handoff, str(relative)) is None:
                raise ValueError(f"无效的任务交接路径：{relative}")
        for name in subdirs:
            _directory(handoff, parent / name)
        for name in files:
            relative = parent / name
            if ordinary_project_file(handoff, relative) is None:
                raise ValueError(f"任务交接输入不是普通文件：{relative}")
            _directory(project, parent)
            if not _already_installed(handoff, project, relative):
                pending.append(relative)

    for relative in pending:
        _directory(project, relative.parent, create=True)
        target = project / relative
        temporary = None
        try:
            with NamedTemporaryFile(dir=target.parent, prefix=".forchat-handoff-", delete=False) as dst:
                temporary = Path(dst.name)
                with open_resolved_file(lambda: ordinary_project_file(handoff, relative)) as (_, src, _):
                    shutil.copyfileobj(src, dst)
            _directory(project, relative.parent)
            try:
                if os.name == "nt":
                    temporary.rename(target)  # Windows fails if the target already exists.
                else:
                    os.link(temporary, target)
            except FileExistsError:
                if not _already_installed(handoff, project, relative):
                    raise
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
