"""Environment diagnostics must come from the host, not command output."""

import importlib
import json
from subprocess import CompletedProcess
from types import SimpleNamespace

import pytest

from forchat.command_result import observe_command
from forchat.heavy_node_commands import bind_heavy_commands, fingerprint
from forchat.isolation import workspace_scope


COMMAND = importlib.import_module("forchat.tools.run_command")


def _observe(events, call_id="test", **options):
    log = SimpleNamespace(append=lambda kind, **fields: events.append((kind, fields)), artifact=lambda *args, **kw: "x")
    return observe_command(log, SimpleNamespace(id="n001", delivery=1),
                           {"ts": 1, "tool": "bash", "tool_call_id": call_id}, **options)


def test_missing_probe_never_spawns_and_is_rechecked_after_tool_install(tmp_path, monkeypatch):
    calls, events = [], []
    available = False

    def resolve(name):
        return ("fake-node.exe", None) if available else (None, f"找不到可执行文件：{name}")

    def invoke(argv, **kwargs):
        calls.append(argv)
        return CompletedProcess(argv, 0, "v22.15.0", "")

    monkeypatch.setattr(COMMAND, "_resolve_executable", resolve)
    monkeypatch.setattr(COMMAND, "_shell_argv", lambda command, **kw: ["shell", command])
    monkeypatch.setattr(COMMAND.subproc, "run", invoke)
    with workspace_scope(tmp_path):
        for argv in (["node", "--version"], "node --version", "node --version"):
            with _observe(events) as execution:
                result = COMMAND.run_command(argv)
            assert execution.get("environment_blocker") == {
                "tool": "node", "cwd": str(tmp_path), "reason": "executable_missing",
            }
            assert "owner:environment" in result
        assert calls == []
        assert [kind for kind, _ in events] == ["command_environment_blocked"] * 3
        available = True
        with _observe(events) as execution:
            assert "exit=0" in COMMAND.run_command("node --version")
        assert not execution.get("environment_blocker")
        assert len(calls) == 1


@pytest.mark.parametrize("tool", ["npm", "npx", "pnpm", "python3"])
def test_missing_scoped_tool_probe_reports_canonical_tool(tmp_path, monkeypatch, tool):
    monkeypatch.setattr(COMMAND, "_resolve_executable", lambda name: (None, f"找不到可执行文件：{name}"))
    monkeypatch.setattr(COMMAND.shutil, "which", lambda *args, **kw: None)
    monkeypatch.setattr(COMMAND, "_shell_argv", lambda command, **kw: ["shell", command])
    with workspace_scope(tmp_path), _observe([]) as observed:
        assert "owner:environment" in COMMAND.run_command(f"{tool} --version")
    assert observed["environment_blocker"]["tool"] == ("python" if tool == "python3" else tool)


def test_compound_command_output_and_expected_negative_cannot_report_missing_tool(tmp_path, monkeypatch):
    calls, events = [], []

    def invoke(argv, **kwargs):
        calls.append(argv)
        return CompletedProcess(argv, 1, "错误：找不到可执行文件：node", "CommandNotFoundException")

    monkeypatch.setattr(COMMAND, "_resolve_executable", lambda name: (None, f"找不到可执行文件：{name}"))
    monkeypatch.setattr(COMMAND, "_shell_argv", lambda command, **kw: ["shell", command])
    monkeypatch.setattr(COMMAND.subproc, "run", invoke)
    with workspace_scope(tmp_path):
        with _observe(events) as execution:
            assert "exit=1" in COMMAND.run_command("echo runtime; node --version")
        assert not execution.get("environment_blocker")
        with _observe(events, expected_negative=True) as execution:
            assert "exit=1" in COMMAND.run_command("node --version")
        assert not execution.get("environment_blocker")
    assert len(calls) == 2
    assert not events


@pytest.mark.parametrize(("manifest", "reason"), [
    ({"pnpm": {"overrides": {"vite": "1.0.0"}}}, "managed_dependencies_invalid"),
    ({}, "managed_dependencies_missing"),
])
def test_managed_install_blocker_has_trusted_reason_and_keeps_return_code(tmp_path, manifest, reason):
    path = tmp_path / "package.json"
    path.write_text(json.dumps(manifest), encoding="utf8")
    events = []
    bound = bind_heavy_commands({"bash": ({}, lambda raw: "ordinary")}, tmp_path, tmp_path / "run")
    args = {"command": ["pnpm", "install", "--frozen-lockfile"]}
    with workspace_scope(tmp_path), _observe(events) as observed:
        text = bound["bash"][1](json.dumps(args))
    assert "exit=1" in text and "owner:environment" in text
    assert observed["environment_blocker"]["reason"] == reason
    assert observed["environment_blocker"]["inputs_sha256"] == fingerprint(path.read_bytes(), b"")
    assert not (tmp_path / "node_modules").exists()


def test_identical_managed_inputs_share_identity_but_manifest_changes_refresh_it(tmp_path):
    args = {"command": ["pnpm", "install", "--frozen-lockfile"]}
    bound = bind_heavy_commands({"bash": ({}, lambda raw: "ordinary")}, tmp_path, tmp_path / "run")
    for name in ("first", "second"):
        tree = tmp_path / name
        tree.mkdir()
        (tree / "package.json").write_text('{"name":"project"}', encoding="utf8")

    def identity(name):
        with workspace_scope(tmp_path), _observe([]) as observed:
            assert "exit=1" in bound["bash"][1](json.dumps({**args, "cwd": name}))
        return observed["environment_blocker"]["inputs_sha256"]

    original = identity("first")
    assert identity("second") == original
    (tmp_path / "second" / "package.json").write_text('{"name":"project","version":"1.0.0"}', encoding="utf8")
    assert identity("second") != original
