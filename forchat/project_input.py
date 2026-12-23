"""Select working files for an existing project's isolated run workspace."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path, PureWindowsPath

from .atomic_file import ordinary_project_directory as ordinary_project_directory
from .atomic_file import ordinary_project_file as ordinary_project_file
from .input_snapshot import freeze_input_tree
from .policy import DENY_PARTS, DENY_SUFFIXES
from .workspace_scan import IGNORED_PARTS
from .worktree import git_at

_PRIVATE = DENY_PARTS | IGNORED_PARTS | {
    ".sessions", ".triggers", ".codegraph", ".codex", ".gnupg", ".kube", ".screenshots",
    ".npmrc", ".pypirc", ".netrc", "_netrc", ".git-credentials", ".envrc",
    "id_dsa", "id_ecdsa", "credentials.json", "credentials.yaml", "credentials.yml",
    "secrets.json", "secrets.yaml", "secrets.yml", "secrets.toml",
    ".mypy_cache", ".ruff_cache", ".cache", ".tox", ".next", "dist", "build",
}
_GIT_LISTING = ["--no-optional-locks", "-c", "core.fsmonitor=false"]
_BUILD_OUTPUTS = {"build", "dist"}


def excluded_input_name(name: str) -> bool:
    part = name.casefold()
    return (part in _PRIVATE or part.startswith((".env.", ".forchat"))
            or Path(part).suffix in DENY_SUFFIXES or part.endswith(".env"))


def is_build_output_name(name: str) -> bool:
    return name.casefold() in _BUILD_OUTPUTS


def relative_project_file(root: Path, raw: str) -> Path | None:
    if (not raw or len(raw) > 4096 or raw.startswith(("//", "\\\\"))
            or any(ord(char) < 32 for char in raw) or ".." in raw.replace("\\", "/").split("/")):
        return None
    path = Path(raw)
    if path.is_absolute():
        if not path.is_relative_to(root):
            return None
        path = path.relative_to(root)
    if not path.parts or path.anchor or any(
        excluded_input_name(part) or ":" in part or "\\" in part
        or (os.name == "nt" and (part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()))
        for part in path.parts
    ):
        return None
    return path


def git_project_root(source: object) -> Path | None:
    if not isinstance(source, (str, Path)) or not source:
        return None
    path = Path(source)
    marker = path / ".git"
    if (not path.is_absolute() or path.drive.startswith("\\\\") or path == path.parent
            or excluded_input_name(path.name)):
        return None
    try:
        if (path.resolve() == path and path.is_dir() and marker.resolve() == marker
                and (marker.is_dir() or marker.is_file())):
            return path
    except (OSError, RuntimeError):
        return None
    return None


def git_entries(root: Path, pathspec: Path = Path(".")) -> set[Path] | None:
    repo = next((path for path in (root, *root.parents) if (path / ".git").exists()), None)
    if repo is None:
        return None
    try:
        result = git_at(
            repo, *_GIT_LISTING, "--literal-pathspecs", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", pathspec.as_posix(),
            cwd=root, timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("无法读取此项目的 Git 文件清单") from exc
    if result.returncode:
        raise ValueError("无法读取此项目的 Git 文件清单：" + result.stderr.strip()[:240])
    entries = set()
    for item in result.stdout.split("\0"):
        if item:
            path = Path(item)
            entries.add(path)
            entries.update(path.parents)
    return entries


def is_tracked_file(root: Path, relative: Path) -> bool:
    name = relative.as_posix()
    result = git_at(
        root, *_GIT_LISTING, "--literal-pathspecs", "ls-files", "-z", "--stage", "--error-unmatch", "--", name,
        timeout=5,
    )
    metadata, separator, tracked = result.stdout.partition("\t")
    fields = metadata.split()
    return (result.returncode == 0 and bool(separator) and tracked == name + "\0"
            and len(fields) == 3 and fields[0] in ("100644", "100755") and fields[2] == "0")


def input_filter(root: Path, *, use_git: bool, omit_workspace: bool = False, verified_outputs=()):
    listed = git_entries(root) if use_git else None
    retained_paths = set()
    for path in map(Path, verified_outputs):
        if (not path.anchor and ".." not in path.parts
                and all(is_build_output_name(part) or part.casefold() == ".screenshots" or not excluded_input_name(part)
                        for part in path.parts)):
            retained_paths.update((path, *path.parents))

    def ignore(directory, names):
        relative = Path(directory).relative_to(root)
        if any(is_build_output_name(part) or part.casefold() == ".screenshots" for part in relative.parts):
            # A version may retain independently checked build outputs, while unreviewed siblings stay out.
            return {name for name in names if relative / name not in retained_paths}
        excluded = {name for name in names if relative / name not in retained_paths
                    and (excluded_input_name(name) or (listed is not None and relative / name not in listed))}
        if omit_workspace and not relative.parts:
            excluded.add("workspace")
        return excluded

    return ignore


def freeze_project(project: Path, destination: Path) -> str:
    root = Path(os.path.abspath(project.expanduser()))
    if root != root.resolve() or not root.is_dir() or excluded_input_name(root.name):
        raise ValueError(f"项目必须是普通的可读取目录：{project}")
    return freeze_input_tree(root, destination, ignore=input_filter(root, use_git=True))
