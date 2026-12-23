"""Workflow catalog registry.

Built-in workflows live in examples/workflows; user-installed workflows live
in the app data directory. A package defines topology and catalog metadata.
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .app_paths import app_data_dir
from .scaffold import init_project
from .workflow_package import SAFE_ID, WorkflowPackageError, load_from_dir

_MODULE_ROOT = Path(__file__).resolve().parent.parent
ROOT = _MODULE_ROOT if (_MODULE_ROOT / "examples" / "workflows").is_dir() else Path.cwd()
BUILTIN_WORKFLOWS = ROOT / "examples" / "workflows"


class WorkflowRegistry:
    def __init__(
        self,
        builtin_root: Path | None = None,
        installed_root: Path | None = None,
        state_path: Path | None = None,
    ) -> None:
        self.builtin_root = Path(builtin_root or BUILTIN_WORKFLOWS)
        self.installed_root = Path(installed_root or app_data_dir() / "workflows")
        self.state_path = Path(state_path or self.installed_root.parent / "workflow-state.json")
        self.records: dict[str, dict[str, Any]] = {}
        self.errors: dict[str, str] = {}
        self.state: dict[str, dict[str, Any]] = {}
        self._load_state()
        self.reload()

    def _load_state(self) -> None:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self.state = data
        except (OSError, ValueError):
            self.state = {}

    def _save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.state_path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(self.state_path)

    def _record(self, path: Path, builtin: bool) -> dict[str, Any]:
        package = load_from_dir(path)
        if package is not None:
            manifest = package
        else:
            workflow_path = path / "workflow.json"
            raw = json.loads(workflow_path.read_text(encoding="utf-8"))
            manifest = {
                "id": path.name,
                "name": raw.get("name") or path.name,
                "version": str(raw.get("version") or "0"),
                "description": "",
                "category": "uncategorized",
                "tags": [],
                "entry": "workflow.json",
                "inputs": {},
                "outputs": {},
                "triggers": [],
                "permissions": [],
                "checks": [],
            }
        item = dict(manifest)
        item.update({
            "builtin": builtin,
            "path": str(path),
            "enabled": self.state.get(item["id"], {}).get("enabled", not item.get("draft", False)),
        })
        return item

    def reload(self) -> None:
        records: dict[str, dict[str, Any]] = {}
        errors: dict[str, str] = {}
        for root, builtin in ((self.builtin_root, True), (self.installed_root, False)):
            if not root.is_dir():
                continue
            for path in sorted(root.iterdir()):
                if not path.is_dir() or not (path / "workflow.json").is_file():
                    continue
                try:
                    item = self._record(path, builtin)
                    records[item["id"]] = item
                except (OSError, ValueError, WorkflowPackageError) as exc:
                    errors[path.name] = str(exc)[:240]
        self.records = records
        self.errors = errors

    def list(self) -> list[dict[str, Any]]:
        return sorted(self.records.values(), key=lambda item: (str(item.get("category") or ""), str(item["name"])))

    def get(self, workflow_id: str) -> dict[str, Any] | None:
        item = self.records.get(workflow_id)
        return dict(item) if item else None

    def set_enabled(self, workflow_id: str, enabled: bool) -> dict[str, Any] | None:
        item = self.records.get(workflow_id)
        if item is None:
            return None
        self.state[workflow_id] = {"enabled": bool(enabled), "updated_at": time.time()}
        self._save_state()
        item["enabled"] = bool(enabled)
        return dict(item)

    def create_draft(self, workflow_id: str, name: str, preset: str, library: Path,
                     reuse_cases=None, requirement: str = "") -> dict[str, Any]:
        if not isinstance(workflow_id, str) or not SAFE_ID.fullmatch(workflow_id):
            raise ValueError("invalid workflow id")
        if self.get(workflow_id) or (self.installed_root / workflow_id).exists():
            raise FileExistsError(f"workflow already exists: {workflow_id}")
        target = self.installed_root / workflow_id
        self.installed_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".draft-", dir=self.installed_root) as temporary:
            pending = Path(temporary) / "package"
            init_project(pending, workflow_id=workflow_id, name=name, preset=preset,
                         library=library, draft=True, reuse_cases=reuse_cases, requirement=requirement)
            pending.rename(target)
        self.reload()
        return self.records[workflow_id]

    def install(self, source: str | Path, force: bool = False) -> dict[str, Any]:
        source_dir = Path(source).resolve()
        if not source_dir.is_dir():
            raise ValueError("source must be a directory")
        package = load_from_dir(source_dir)
        if package is None:
            raise ValueError("source must contain workflow.package.json")
        workflow_id = package["id"]
        target = self.installed_root / workflow_id
        if target.exists() and not force:
            raise ValueError(f"workflow already installed: {workflow_id}")
        self.installed_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".install-", dir=self.installed_root) as temporary:
            pending = Path(temporary) / "package"
            shutil.copytree(source_dir, pending)
            if force and target.exists():
                shutil.rmtree(target)
            pending.rename(target)
        self.reload()
        installed = self.get(workflow_id)
        if installed is None:
            raise ValueError(f"installed workflow is not loadable: {workflow_id}")
        return installed
