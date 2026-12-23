"""Exercise the documented CLI without starting an installer or a model request."""
import json
import shutil
from pathlib import Path

import pytest

from forchat import installed_delivery, installed_evidence, installed_runner
from forchat.installed_binding import pinned_registration, registered
from forchat.isolation import ProjectIsolation, bound_workspace, current
from forchat.primitives import EventLog
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.session_store import SessionStore
from forchat.subproc import SandboxUnavailable


def test_cli_pins_registration_and_binds_project_isolation_before_case_launch(tmp_path, monkeypatch):
    package = Path(installed_runner.__file__).resolve().parent.parent / "examples/workflows/installed-delivery"
    shutil.copytree(package, tmp_path / "examples/workflows/installed-delivery")
    monkeypatch.setattr(installed_runner, "__file__", str(tmp_path / "forchat/installed_runner.py"))
    monkeypatch.setenv("FORCHAT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(installed_delivery, "platform", "win32")
    profile = tmp_path / ".sessions"
    store = SessionStore(profile)
    project = store.create_project("CLI install check")
    target = tmp_path / "target"
    source = target / "source"
    source.mkdir(parents=True)
    header = bytearray(64)
    header[:2] = b"MZ"
    header[60:64] = len(header).to_bytes(4, "little")
    (target / "setup.exe").write_bytes(header + b"PE\0\0")
    (target / "adapter.py").write_text(
        "from pathlib import Path\n"
        "from forchat.installed_delivery import installer_digest\n"
        "def freeze():\n"
        "    setup = Path(__file__).with_name('setup.exe')\n"
        "    return dict(candidate='v1', installer=str(setup), installer_sha256=installer_digest(setup), payload={})\n"
        "def typecheck(): return 'ok'\n", encoding="utf-8",
    )
    config = target / "config.json"
    values = dict(project_id=project["id"], workspace="source", adapter="adapter.py", exe="app.exe",
                  database="data.db", write_roots=["."])
    config.write_text(json.dumps(values), encoding="utf-8")
    assert installed_runner.main([str(config), "--register"]) == 0
    calls = []

    def blocked_launch(command, **kwargs):
        assert isinstance(current(), ProjectIsolation)
        assert bound_workspace() == source
        assert Path(command[0]).is_relative_to(source / ".forchat-sandbox-tmp")
        assert Path(command[0]).read_bytes() == (target / "setup.exe").read_bytes()
        calls.append(command)
        raise SandboxUnavailable("Fixture blocked before the OS launch")

    monkeypatch.setattr(installed_delivery, "run", blocked_launch)
    plan = {"case": "launch", "steps": [{"op": "click", "name": "open"}, {"op": "visible", "selector": "main"}]}
    partial = tool_chunks([("report", {"verdict": "FAIL", "summary": "Installation blocked."})])
    provider = FakeProvider(TemplateResponder({
        "coordinator": [
            tool_chunks([("freeze_installer", {})]),
            tool_chunks([("spawn", {"template": "reviewer", "task": "Verify", "wait": True})]),
            partial,
        ],
        "reviewer": [tool_chunks([("verify_installed", {"candidate": "v1", "plan": plan})]), partial],
    }))
    monkeypatch.setattr(installed_runner, "make_provider", lambda: (provider, "fake"))
    assert installed_runner.main([project["id"], "Verify the app"]) == 1
    (run,) = (tmp_path / ".runs").glob("installed-*")
    assert pinned_registration(run) == registered(profile, project["id"])
    (case,) = [event for event in EventLog.iter_existing(run) if event["type"] == "installed_case"]
    assert len(calls) == 1 and case["kind"] == "blocked" and case["ok"] is False
    receipt = json.loads((run / case["path"]).read_text(encoding="utf-8"))
    assert [step["status"] for step in receipt["assertions"]] == ["unreached", "unreached"]

    config.write_text(json.dumps({**values, "exe": "new.exe"}), encoding="utf-8")
    assert installed_runner.main([str(config), "--register"]) == 0
    monkeypatch.setattr(installed_runner, "make_provider",
                        lambda: pytest.fail("changed registration started a model session"))
    with pytest.raises(ValueError, match="安装目标绑定与运行开始时不同"):
        installed_runner.main([project["id"], "Continue", "--resume", run.name])


def test_check_evidence_cli_reports_verified_status_when_host_verifier_accepts(monkeypatch, capsys):
    monkeypatch.setattr(installed_evidence, "installed_evidence_problem", lambda *args: "")
    monkeypatch.setattr(installed_runner, "make_provider", lambda: pytest.fail("a read-only query started execution"))
    assert installed_runner.main(["project", "--check-evidence", "installed-test", "--source-commit", "a" * 40]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "passed"}
