"""Workflow registry self-check."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat.workflow_registry import WorkflowRegistry

ROOT = Path(__file__).resolve().parents[1]
MINIMAL = ROOT / "examples" / "workflows" / "minimal"


def test_registry_install_and_toggle() -> None:
    base = tmpdir()
    builtin = base / "builtin"
    builtin.mkdir()
    shutil.copytree(MINIMAL, builtin / "minimal")
    registry = WorkflowRegistry(builtin, base / "installed", base / "state.json")
    assert registry.get("minimal")["enabled"] is True

    installed = registry.install(MINIMAL)
    assert installed["id"] == "minimal"
    assert registry.get("minimal")["builtin"] is False
    assert registry.set_enabled("minimal", False)["enabled"] is False

    try:
        registry.install(MINIMAL)
    except ValueError:
        pass
    else:
        raise AssertionError("duplicate install should fail")


def test_registry_lists_legacy_workflow() -> None:
    base = tmpdir()
    builtin = base / "builtin"
    legacy = builtin / "legacy"
    legacy.mkdir(parents=True)
    (legacy / "workflow.json").write_text(
        '{"name": "legacy", "version": 1, "entry": "root", "workers": {}}',
        encoding="utf-8",
    )
    registry = WorkflowRegistry(builtin, base / "installed", base / "state.json")
    item = registry.get("legacy")
    assert item and item["builtin"] is True and item["category"] == "uncategorized"


def main() -> int:
    return run("Workflow 注册表自检", [
        ("安装与启停", test_registry_install_and_toggle),
        ("兼容旧 workflow", test_registry_lists_legacy_workflow),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
