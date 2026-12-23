"""Per-run isolation options and runtime settings."""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat.run_guard import ResourceBlocked, ensure_disk_space, ensure_workspace_budget
from forchat.run_http import start_options
from forchat.settings_store import SettingsStore
from forchat.worker_limiter import WorkerLimiter


def test_start_options_defaults_and_overrides() -> None:
    old = {key: os.environ.get(key) for key in ("FORCHAT_DEFAULT_NETWORK", "FORCHAT_WORKTREES")}
    try:
        os.environ.pop("FORCHAT_DEFAULT_NETWORK", None)
        os.environ.pop("FORCHAT_WORKTREES", None)
        assert start_options({}) == {}
        os.environ["FORCHAT_DEFAULT_NETWORK"] = "none"
        os.environ["FORCHAT_WORKTREES"] = "1"
        defaults = start_options({})
        assert defaults["isolation"].network == "none"
        assert defaults["worktrees"] is True
        override = start_options({"isolation": {"network": "egress"}, "worktrees": False,
                                  "memory_mb": 256, "run_memory_mb": 1024,
                                  "run_cpu_seconds": 30, "run_disk_mb": 2048})
        assert override["isolation"].network == "egress"
        assert override["worktrees"] is False
        assert override["memory_mb"] == 256
        assert override["run_memory_mb"] == 1024
        assert override["run_cpu_seconds"] == 30
        assert override["run_disk_mb"] == 2048
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_settings_persist_isolation_switches() -> None:
    path = tmpdir() / "settings.json"
    store = SettingsStore(path)
    store.save({"network_isolation": True, "worktrees": True})
    public = store.public()
    assert public["network_isolation"] is True
    assert public["worktrees"] is True
    assert os.environ["FORCHAT_DEFAULT_NETWORK"] == "none"
    assert os.environ["FORCHAT_WORKTREES"] == "1"
    store.save({"network_isolation": False, "worktrees": False})
    assert store.public()["network_isolation"] is False
    assert store.public()["worktrees"] is False


def test_global_worker_limiter() -> None:
    limiter = WorkerLimiter(2)
    assert limiter.acquire() is True
    assert limiter.acquire() is True
    assert limiter.acquire(timeout=0.01) is False
    assert limiter.active == 2
    limiter.release()
    assert limiter.acquire(timeout=0.01) is True
    limiter.release()
    limiter.release()


def test_disk_admission_guard() -> None:
    ensure_disk_space(tmpdir(), 1)
    try:
        ensure_disk_space(tmpdir(), 10**9)
    except ResourceBlocked:
        return
    raise AssertionError("low disk must block run admission")


def test_workspace_budget() -> None:
    root = tmpdir()
    (root / "big.bin").write_bytes(b"x" * (2 * 1024 * 1024))
    try:
        ensure_workspace_budget(root, 1)
    except ResourceBlocked:
        return
    raise AssertionError("workspace over budget must be rejected")


def main() -> int:
    return run("运行隔离设置自检", [
        ("per-run start options", test_start_options_defaults_and_overrides),
        ("settings persistence", test_settings_persist_isolation_switches),
        ("global worker limiter", test_global_worker_limiter),
        ("disk admission guard", test_disk_admission_guard),
        ("workspace budget", test_workspace_budget),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
