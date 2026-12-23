"""Workflow package contract self-check."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run

from forchat.run_definition import load_definition
from forchat.workflow_package import (
    WorkflowPackageError,
    load_from_dir,
    validate_package,
)
from forchat.workflow_registry import WorkflowRegistry

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "examples" / "workflows" / "minimal"
HEAVY = WORKFLOW.with_name("heavy")


def test_minimal_package_loads() -> None:
    package = load_from_dir(WORKFLOW)
    assert package is not None
    assert package["id"] == "minimal"
    assert package["inputs"]["goal"]["required"] is True
    assert package["entry"] == "workflow.json"


def test_package_rejects_entry_escape() -> None:
    package = json.loads((WORKFLOW / "workflow.package.json").read_text(encoding="utf-8"))
    package["entry"] = "../outside.json"
    try:
        validate_package(package, WORKFLOW)
    except WorkflowPackageError:
        return
    raise AssertionError("entry escape must fail")


def test_package_rejects_bad_io_type() -> None:
    package = json.loads((WORKFLOW / "workflow.package.json").read_text(encoding="utf-8"))
    package["outputs"]["report"] = {"type": "nonsense"}
    try:
        validate_package(package, WORKFLOW)
    except WorkflowPackageError:
        return
    raise AssertionError("invalid output type must fail")


def test_missing_package_is_optional() -> None:
    with TemporaryDirectory(prefix="forchat-workflow-package-") as folder:
        root = Path(folder)
        directory = root / "bare-workflow"
        directory.mkdir()
        (directory / "workflow.json").write_text(json.dumps({
            "name": directory.name,
            "entry": "root",
            "workers": {"root": {"role": "Deliver the work using report.", "tools": ["report"]}},
        }), encoding="utf-8")
        assert load_from_dir(directory) is None
        registry = WorkflowRegistry(builtin_root=root, installed_root=root / "installed")
        item = registry.get(directory.name)
        assert item is not None and item["enabled"]
        assert item["entry"] == "workflow.json"
        assert load_definition(directory / item["entry"]).name == directory.name


def test_heavy_package_loads_its_definition() -> None:
    from test_worker_workflow_contracts import _workflow

    package = load_from_dir(HEAVY)
    assert package is not None and package["id"] == "heavy"
    assert package["entry"] == "workflow.json"
    definition = _workflow(package["id"])
    assert definition.name == package["id"]
    coordinator = definition.workers[definition.entry]
    assert coordinator.required_review in coordinator.can_spawn


def main() -> int:
    return run("Workflow 包契约自检", [
        ("minimal 包可加载", test_minimal_package_loads),
        ("拒绝 entry 越界", test_package_rejects_entry_escape),
        ("拒绝错误 IO 类型", test_package_rejects_bad_io_type),
        ("包元数据可选", test_missing_package_is_optional),
        ("Heavy 包与定义可加载", test_heavy_package_loads_its_definition),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
