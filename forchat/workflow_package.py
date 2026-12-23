"""Workflow package metadata contract and loader.

`workflow.json` remains the executable topology. `workflow.package.json`
carries catalog metadata: identity, version, inputs/outputs, triggers,
permissions and human-readable acceptance checks.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

PACKAGE_FILENAME = "workflow.package.json"
SCHEMA_VERSION = "1"
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
VALUE_TYPES = {"string", "number", "integer", "boolean", "object", "array"}
PERMISSIONS = {"network", "filesystem", "clipboard", "browser", "process"}


class WorkflowPackageError(ValueError):
    pass


def _check_io(spec: Any, field: str) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise WorkflowPackageError(f"{field} must be an object")
    value_type = spec.get("type")
    if value_type not in VALUE_TYPES:
        raise WorkflowPackageError(f"{field}.type must be one of {sorted(VALUE_TYPES)}")
    if "required" in spec and not isinstance(spec["required"], bool):
        raise WorkflowPackageError(f"{field}.required must be boolean")
    if "description" in spec and not isinstance(spec["description"], str):
        raise WorkflowPackageError(f"{field}.description must be a string")
    return spec


def validate_package(data: dict[str, Any], base_dir: Path | str | None = None) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise WorkflowPackageError("workflow package must be an object")
    for field in ("schema_version", "id", "name", "version", "entry"):
        if field not in data:
            raise WorkflowPackageError(f"{field} is required")
    if data["schema_version"] != SCHEMA_VERSION:
        raise WorkflowPackageError("unsupported workflow package schema_version")
    if not SAFE_ID.match(str(data["id"])):
        raise WorkflowPackageError("invalid workflow id")
    if not isinstance(data["name"], str) or not data["name"].strip():
        raise WorkflowPackageError("workflow name is required")
    if not isinstance(data["version"], str) or not data["version"].strip():
        raise WorkflowPackageError("workflow version must be a string")
    entry = data.get("entry")
    if not isinstance(entry, str) or not entry or Path(entry).is_absolute() or ".." in Path(entry).parts:
        raise WorkflowPackageError("workflow entry must be a safe relative path")
    if base_dir is not None:
        root = Path(base_dir).resolve()
        target = (root / entry).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise WorkflowPackageError("workflow entry escapes package directory") from exc
        if not target.is_file():
            raise WorkflowPackageError(f"workflow entry not found: {entry}")
    for field in ("inputs", "outputs"):
        values = data.get(field, {})
        if not isinstance(values, dict):
            raise WorkflowPackageError(f"{field} must be an object")
        for name, spec in values.items():
            _check_io(spec, f"{field}.{name}")
    triggers = data.get("triggers", [])
    if not isinstance(triggers, list) or any(not isinstance(item, str) or not item for item in triggers):
        raise WorkflowPackageError("triggers must be an array of non-empty strings")
    if len(set(triggers)) != len(triggers):
        raise WorkflowPackageError("triggers must be unique")
    permissions = data.get("permissions", [])
    if not isinstance(permissions, list) or any(item not in PERMISSIONS for item in permissions):
        raise WorkflowPackageError(f"permissions must be a subset of {sorted(PERMISSIONS)}")
    checks = data.get("checks", [])
    if not isinstance(checks, list) or any(not isinstance(item, str) for item in checks):
        raise WorkflowPackageError("checks must be an array of strings")
    return dict(data)


def load_package(path: Path | str, base_dir: Path | str | None = None) -> dict[str, Any]:
    package_path = Path(path)
    try:
        data = json.loads(package_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WorkflowPackageError(f"cannot read workflow package: {exc}") from exc
    return validate_package(data, base_dir if base_dir is not None else package_path.parent)


def load_from_dir(workflow_dir: Path | str) -> dict[str, Any] | None:
    directory = Path(workflow_dir)
    path = directory / PACKAGE_FILENAME
    if not path.is_file():
        return None
    return load_package(path, directory)
