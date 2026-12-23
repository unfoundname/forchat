"""Report revalidates the selected project manifest inside the actual workspace."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import run, tmpdir

from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers.fake import FakeProvider, tool_chunks


def test_report_rechecks_selected_project_surface() -> None:
    workspace = RunWorkspace.at(tmpdir())
    manifest = workspace.root / "project" / "docs" / "surface.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"items": ["entry:a"]}), encoding="utf-8")
    turns = [
        tool_chunks([("write_contract", {"key": "interface", "content": "v1", "covers": ["entry:a"]})]),
        tool_chunks([("check_contract_coverage", {"surface_path": "project/docs/surface.json"})]),
        tool_chunks([("change_manifest", {})]),
        tool_chunks([("report", {"summary": "old coverage must not pass", "verdict": "PASS"})]),
        tool_chunks([("write_contract", {"key": "interface", "content": "v2", "replace": True,
                                        "covers": ["entry:a", "entry:b"]})]),
        tool_chunks([("report", {"summary": "current coverage verified", "verdict": "PASS"})]),
    ]

    def change_manifest(_):
        manifest.write_text(json.dumps({"items": ["entry:a", "entry:b"]}), encoding="utf-8")
        return "manifest changed"

    external = {"change_manifest": ({"type": "function", "function": {"name": "change_manifest"}},
                                     change_manifest)}
    definition = WorkflowDef.from_dict({
        "name": "coverage", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {"root": {"role": "Verify and report", "require_coverage": True,
                             "tools": ["write_contract", "check_contract_coverage", "change_manifest", "report"]}},
    }, tmpdir(), known_tools=set(external))
    runtime = Runtime(definition, FakeProvider(lambda _: turns.pop(0)), tmpdir(),
                      workspace=workspace, external_tools=external)
    worker = runtime.start("Verify the project manifest")
    assert worker.status == "done", worker.report
    assert runtime.log.query(type="report_rejected")[0]["reason"] == "coverage"
    assert any("entry:b" in str(e) for e in runtime.log.query(type="contract_violation"))
    selected = json.loads((runtime.dir / "state.json").read_text(encoding="utf-8"))
    assert selected["coverage_surfaces"][worker.id] == str(manifest.resolve())


def test_surface_cannot_escape_worker_workspace() -> None:
    workspace = RunWorkspace.at(tmpdir())
    definition = WorkflowDef.from_dict({"name": "coverage", "workers": {
        "root": {"role": "Verify and report", "tools": ["report"]},
    }}, tmpdir())
    runtime = Runtime(definition, FakeProvider(lambda _: []), tmpdir(), workspace=workspace)
    worker = runtime._create_worker("root", "test", parent=None, depth=0)
    problem = runtime._tool_check_contract_coverage(worker, definition.workers["root"],
                                                   {"surface_path": "../outside.json"})
    assert "越界" in problem
    runtime.log.close()


if __name__ == "__main__":
    raise SystemExit(run("Project coverage", [
        ("current selected surface", test_report_rechecks_selected_project_surface),
        ("workspace containment", test_surface_cannot_escape_worker_workspace),
    ]))
