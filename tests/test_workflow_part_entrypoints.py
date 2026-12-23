"""Exercise the same declared part through the CLI and the run HTTP endpoint."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from test_dot_memory_runtime import _local_server
from test_server import _wait_done

from forchat import __main__ as cli
from forchat.primitives import EventLog
from forchat.providers import FakeProvider, tool_chunks
from forchat.server_manager import RunManager


def _fixture(root: Path) -> Path:
    definition = root / "selection" / "workflow.json"
    definition.parent.mkdir(parents=True)
    definition.write_text(json.dumps({
        "name": "selection",
        "entry": "root",
        "limits": {"shared_workspace": True},
        "parts": {"interface": {"name": "仅界面", "entry": "page"}},
        "workers": {
            "root": {"role": "Run the complete workflow.", "can_spawn": ["service", "page"]},
            "service": {"role": "Implement the service."},
            "page": {"role": "Deliver and report the interface.", "tools": ["report"]},
        },
    }), encoding="utf-8")
    return definition


def test_cli_part_uses_frozen_project_seed(tmp_path, monkeypatch):
    from forchat.project_working_directory import resolve_snapshot_workspace

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FORCHAT_DATA_DIR", str(tmp_path / "profile"))
    monkeypatch.setattr(cli, "connect_from_config", lambda: None)
    project = tmp_path / "project"
    project.mkdir()
    (project / "existing-service.txt").write_text("baseline", encoding="utf-8")
    package = _fixture(tmp_path / "workflows")

    def execute(definition, directory, goal):
        assert goal == "Review interface interactions"
        manifest = json.loads((directory / "workflow.json").read_text(encoding="utf-8"))
        assert definition.entry == manifest["entry"] == "page"
        assert set(manifest["workers"]) == {"page"}
        workspace = resolve_snapshot_workspace(directory)
        assert workspace == project / ".worktrees" / directory.name / "workspace"
        assert (workspace / "existing-service.txt").read_text() == "baseline"
        return 0

    monkeypatch.setattr(cli, "_execute", execute)
    monkeypatch.setattr("sys.argv", ["forchat", "--workflow", str(package), "--project-dir", str(project),
                                    "--part", "interface", "Review interface interactions"])
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 0


def test_cli_verify_only_freezes_the_heavy_root_with_independent_review(tmp_path, monkeypatch):
    from forchat.project_working_directory import resolve_snapshot_workspace

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FORCHAT_DATA_DIR", str(tmp_path / "profile"))
    monkeypatch.setattr(cli, "connect_from_config", lambda: None)
    monkeypatch.setattr("forchat.api_balance.require_heavy_balance", lambda name: None)
    project = tmp_path / "project"
    project.mkdir()
    (project / "candidate.txt").write_text("validated source", encoding="utf-8")
    package = tmp_path / "heavy" / "workflow.json"
    package.parent.mkdir()
    package.write_text(json.dumps({
        "name": "heavy", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "Coordinate and sign.", "can_spawn": ["final_verify"], "required_review": "final_verify",
                     "tools": ["spawn", "bash", "run_checks", "report"], "dispatch_acceptance": "commands",
                     "owner_stages": {"owner:build": {"build": []}}, "require_delegated_pass": True},
            "final_verify": {"role": "Independently verify the candidate.", "tools": ["run_checks", "report"],
                             "require_checks": True, "require_dispatch_check_scope": True},
        },
    }), encoding="utf-8")

    def execute(definition, directory, goal):
        assert goal == "Verify this source"
        manifest = json.loads((directory / "workflow.json").read_text(encoding="utf-8"))
        root = manifest["workers"]["root"]
        assert manifest["entry"] == definition.entry == "root"
        assert root["required_review"] == "final_verify" and root["require_delegated_pass"] and root["require_checks"]
        assert "bash" not in root["tools"] and not root.get("owner_stages")
        assert manifest["workers"]["final_verify"]["require_checks"]
        assert (resolve_snapshot_workspace(directory) / "candidate.txt").read_text(encoding="utf-8") == "validated source"
        return 0

    monkeypatch.setattr(cli, "_execute", execute)
    monkeypatch.setattr("sys.argv", ["forchat", "--workflow", str(package), "--project-dir", str(project),
                                    "--verify-only", "Verify this source"])
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 0


def test_http_part_only_starts_selected_graph_and_refuses_unknown_id(tmp_path):
    root = tmp_path / "workflows"
    _fixture(root)
    completion = tool_chunks([("report", {"verdict": "PASS", "summary": "Part finished."})])
    manager = RunManager(tmp_path / "runs", root, lambda: FakeProvider([completion]))
    with _local_server(manager) as origin:
        def submit(part):
            return urlopen(Request(origin + "/runs", data=json.dumps({
                "workflow": "selection", "part_id": part, "goal": "Check the interface",
            }).encode(), headers={"Content-Type": "application/json"}), timeout=10)

        with pytest.raises(HTTPError) as rejected:
            submit("undeclared")
        assert rejected.value.code == 400
        assert not list(manager.runs_root.glob("*/workflow.json"))
        with submit("interface") as response:
            assert response.status == 202
            result = json.load(response)
        assert result["part_id"] == "interface"
        assert _wait_done(manager, result["id"])["status"] == "done"
        run = Path(result["run_dir"])
        events = list(EventLog.iter_existing(run))
        launched = [event["template"] for event in events if event["type"] == "worker_created"]
        assert launched == ["page"]
