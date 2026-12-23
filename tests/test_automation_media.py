"""Device policy tests use labels and arguments only. No hardware is opened."""

import json
import os
import shutil

import pytest
from test_local_development import project_commands

from forchat.checks import run_python_checks

NODE = pytest.mark.skipif(not shutil.which("node"), reason="Node is required")

HARNESS = """
import {writeFileSync} from 'node:fs';
const opts = process.argv.slice(2);
const skip = opts.includes('--skip-real-mic');
const camera = opts.includes('--skip-real-camera');
console.log('MEDIA=' + JSON.stringify([process.env.FORCHAT_TEST_MEDIA,skip,camera,opts.includes('--record')]));
if (!skip || !camera) throw new Error("a real device would have been requested");
"""


@NODE
def test_ordinary_worker_terminal_and_checks_default_to_synthetic_inputs(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_TEST_MEDIA", "physical")
    work = tmp_path / "local project"
    work.mkdir()
    (work / "media.mjs").write_text(HARNESS, encoding="utf8")
    (work / "package.json").write_text(
        json.dumps({"name": "test", "scripts": {"test": "node media.mjs --record"}})
    )
    commands = [{"command": ["node", "media.mjs", "--record"]}]
    if os.name == "nt":
        commands.extend(
            [{"command": "node media.mjs --record | Select-Object -First 1"}, {"command": "npm test"}]
        )
    values = project_commands(tmp_path, commands)
    result = run_python_checks([{"name": "Media", "script": "media.mjs", "args": ["--record"]}], work, 20)
    assert result["status"] == "pass", result
    for text in [*values, result["checks"][0]["stdout"]]:
        assert 'MEDIA=["synthetic",true,true,true]' in text


def test_real_input_grant_binds_to_one_worker_script_and_one_invocation(tmp_path):
    from forchat.automation_media import MediaAccess
    from forchat.primitives import EventLog

    # Branch on the host mode only. This fixture has no media API or device access.
    probe = tmp_path / "probe.py"
    probe.write_text("import os\nprint(os.environ.get('FORCHAT_TEST_MEDIA'))\n")

    def mode():
        result = run_python_checks([{"name": "record", "script": "probe.py"}], tmp_path, 10)
        assert result["status"] == "pass"
        return result["checks"][0]["stdout"].strip()

    log = EventLog(tmp_path / "events")
    policy = MediaAccess(log)

    def permit(wid, allow=True):
        state = policy.snapshot()[wid]
        target = state["checks"][0]
        policy.set_next(wid, state["scope"], target["id"], allow)

    try:
        with policy.worker("alpha", 1, "scope-a"):
            assert mode() == "synthetic"
            permit("alpha")
            from forchat.automation_media import synthetic_checks

            with synthetic_checks():
                assert mode() == "synthetic"
            with policy.worker("beta", 1, "scope-b"):
                assert mode() == "synthetic"
            assert mode() == "physical"
            assert mode() == "synthetic"
            permit("alpha")
            permit("alpha", False)
            assert mode() == "synthetic"
            permit("alpha")
            probe.write_text(probe.read_text() + "# updated\n")
            assert mode() == "synthetic"
            assert len(policy.snapshot()["alpha"]["checks"]) == 1
            with pytest.raises(ValueError):
                policy.set_next("alpha", "scope-a", "old", True)
        assert not policy.snapshot()
        with pytest.raises(ValueError):
            policy.set_next("alpha", "scope-a", "old", True)
        assert len(log.query(type="physical_media_grant_used")) == 1
    finally:
        log.close()


def test_only_a_trusted_operator_can_authorize_a_specific_check(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from test_desktop_authority import service

    from forchat.automation_media import MediaAccess
    from forchat.primitives import EventLog

    monkeypatch.setenv("FORCHAT_WORKSPACE_TOKEN", "workspace-fixture-key")
    headers = {"X-ForChat-Workspace-Token": "workspace-fixture-key"}
    log = EventLog(tmp_path / "ledger")
    access = MediaAccess(log)
    (tmp_path / "check.py").write_text("print('no hardware')\n")
    route = "/runs/automation/test-media"
    try:
        with service(tmp_path) as (api, manager), access.worker("tester", 4, "launch-bound"):
            manager._runtimes["automation"] = SimpleNamespace(test_media=access)
            assert (
                run_python_checks([{"script": "check.py", "name": "probe"}], tmp_path, 10)["status"] == "pass"
            )
            check = access.snapshot()["tester"]["checks"][0]
            data = dict(worker="tester", scope="launch-bound", check=check["id"], allow=True)
            api(route, data, expect=403)
            api(route, data, headers={**headers, "Origin": "https://invalid.example"}, expect=403)
            api(route, {**data, "scope": "old"}, headers=headers, expect=409)
            api(route, {**data, "allow": "yes"}, headers=headers, expect=400)
            assert not access.snapshot()["tester"]["next"]
            assert api(route, data, headers=headers)["next"] == check["id"]
            assert api(route, {**data, "allow": False}, headers=headers)["next"] is None
            manager._runtimes.pop("automation")
    finally:
        log.close()


@NODE
def test_automated_child_launch_preserves_native_node_and_promisify(tmp_path):
    (tmp_path / "check.mjs").write_text("""
import {execFile} from 'node:child_process'
import {promisify} from 'node:util'
import assert from 'node:assert'
const result=await promisify(execFile)(process.execPath,['-e','console.log("child output")'])
assert.equal(result.stdout.trim(),'child output')
assert.equal(result.stderr,'')
""")
    result = run_python_checks([{"script": "check.mjs"}], tmp_path, 15)
    assert result["status"] == "pass", result
