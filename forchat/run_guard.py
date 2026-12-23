"""Admission guards for run and workspace growth."""
from __future__ import annotations

import os
import shutil
from pathlib import Path


class ResourceBlocked(ValueError):
    """A run was refused before it could exhaust local resources."""


def directory_size_mb(path: Path | str) -> int:
    root = Path(path)
    if not root.exists():
        return 0
    total = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name != ".git"]
        for name in filenames:
            try:
                total += (Path(dirpath) / name).stat().st_size
            except OSError:
                continue
    return total // (1024 * 1024)


def ensure_workspace_budget(path: Path | str, maximum_mb: int) -> int:
    if maximum_mb <= 0:
        return 0
    size_mb = directory_size_mb(path)
    if size_mb > maximum_mb:
        raise ResourceBlocked(
            f"workspace {size_mb} MB exceeds FORCHAT_RUN_DISK_MB={maximum_mb}"
        )
    return size_mb


def disk_free_mb(path: Path | str) -> int:
    directory = Path(path).resolve()
    existing = next((parent for parent in (directory, *directory.parents) if parent.is_dir()), directory)
    return shutil.disk_usage(existing).free // (1024 * 1024)


def ensure_disk_space(path: Path | str, minimum_mb: int) -> None:
    if minimum_mb <= 0:
        return
    free_mb = disk_free_mb(path)
    if free_mb < minimum_mb:
        raise ResourceBlocked(
            f"free disk {free_mb} MB is below FORCHAT_MIN_FREE_DISK_MB={minimum_mb}"
        )
