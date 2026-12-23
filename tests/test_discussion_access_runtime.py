"""Exercise both interaction filesystem modes through scheduled real tools."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from forchat.isolation import host_paths_allowed, workspace_scope
from forchat.policy import Policy
from forchat.primitives.store import EventLog
from forchat.providers import FakeProvider, tool_chunks
from forchat.server_manager import RunManager
from forchat.tool_bridge import build


def test_discussion_workspace_then_full_then_workspace(tmp_path):
    package = tmp_path / "workflow.json"
    package.write_text(json.dumps({
        "name": "discussion-access-test", "version": 1, "entry": "agent",
        "limits": {"max_concurrent": 1, "max_total_workers": 1, "shared_workspace": True},
        "workers": {"agent": {
            "role": "Use tools to answer. End with report.",
            "tools": ["read", "write_file", "grep", "bash", "report"], "can_spawn": [],
        }},
    }), encoding="utf-8")
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "inside.txt").write_text("inside fixture", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    source = outside / "source.txt"
    target = outside / "target.txt"
    source.write_text("readable outside fixture", encoding="utf-8")
    seen = []

    class RecordingProvider(FakeProvider):
        def stream(self, model, messages, tools=None):
            seen.append({tool["function"]["name"] for tool in tools})
            return super().stream(model, messages, tools)

    def respond(messages):
        if messages[-1]["role"] == "user":
            return tool_chunks([
                ("read", {"path": "inside.txt"}),
                ("read", {"path": str(source)}),
                ("write_file", {"path": str(target), "content": "full write fixture"}),
                ("grep", {"path": str(outside), "pattern": "readable outside fixture"}),
                ("bash", {"cwd": str(outside), "command": [
                    sys.executable, "-c", "from pathlib import Path; print(Path('source.txt').read_text())",
                ]}),
            ])
        return tool_chunks([("report", {"verdict": "PASS", "summary": "Finished the fixture."})])

    manager = RunManager(
        tmp_path / "runs", tmp_path / "workflows", lambda: RecordingProvider(respond),
        external_tools_factory=build,
    )
    for full in (False, True, False):
        interaction = manager.start_interaction(
            package, tmp_path / "private", [{"role": "user", "content": "Check tools."}],
            seed=seed, allow_host_access=full,
            blocked_external_tools=() if full else ("bash",),
        )
        run_dir = Path(interaction["run_dir"])
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            events = list(EventLog.iter_existing(run_dir))
            if events and events[-1]["type"] == "run_finished":
                break
            time.sleep(0.03)
        assert events[-1]["type"] == "run_finished"
        assert events[-1]["status"] == "done"
        assert ("bash" in seen[-2]) is full
        results = [event["result"] for event in EventLog.iter_existing(run_dir, "tools")
                   if event["type"] == "tool_result"]
        assert any("inside fixture" in result for result in results)
        denied = [event for event in events if event["type"] == "tool_denied"]
        if full:
            assert not denied
            assert target.read_text(encoding="utf-8") == "full write fixture"
            assert any(str(source) in result and "readable outside fixture" in result for result in results)
            assert any(f"cwd={outside}" in result and "readable outside fixture" in result for result in results)
            target.unlink()
        else:
            assert not target.exists()
            assert [event["tool"] for event in denied] == ["read", "write_file", "grep", "bash"]
            assert all("readable outside fixture" not in result for result in results)


def test_full_path_scope_is_reversible_and_keeps_sensitive_path_deny(tmp_path):
    full = Policy(tmp_path, allow_outside_workspace=True)
    restricted = Policy(tmp_path)
    other = tmp_path.parent / "other-drive-example"
    if sys.platform == "win32":
        drive = "D:" if tmp_path.drive.upper() != "D:" else "C:"
        other = Path(drive + "/outside-fixture")
    args = json.dumps({"path": str(other / "regular.txt")})
    assert restricted.check("read", args)
    assert full.check("read", args) is None
    secret = json.dumps({"path": str(other / ".ssh" / "id_ed25519")})
    assert full.check("read", secret)
    assert not host_paths_allowed()
    with workspace_scope(tmp_path, allow_host_paths=True):
        assert host_paths_allowed()
        with workspace_scope(tmp_path):
            assert not host_paths_allowed()
        assert host_paths_allowed()
    assert not host_paths_allowed()
