"""Default locations for mutable ForChat state."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def _external_data_path(path: Path) -> Path:
    resolved = path.resolve()
    checkout = Path(__file__).resolve().parents[1]
    if (checkout / ".git").exists() and resolved.is_relative_to(checkout):
        raise ValueError("ForChat 应用数据目录必须位于源码仓库外")
    return resolved


def app_data_dir() -> Path:
    configured = os.environ.get("FORCHAT_DATA_DIR")
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise ValueError("FORCHAT_DATA_DIR 必须是绝对路径")
        return _external_data_path(path)

    home = Path.home()
    if os.name == "nt":
        local = Path(os.environ.get("LOCALAPPDATA", "")).expanduser()
        base = local if local.is_absolute() else home / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = home / "Library" / "Application Support"
    else:
        xdg = Path(os.environ.get("XDG_DATA_HOME", "")).expanduser()
        base = xdg if xdg.is_absolute() else home / ".local" / "share"
    return _external_data_path(base / "ForChat")


def app_runs_dir() -> Path:
    return app_data_dir() / ".runs"
