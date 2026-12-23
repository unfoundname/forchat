import json
import subprocess
from importlib import import_module

import pytest

from forchat.electron_build_cache import prepare_resource_editor
from forchat.isolation import ProjectIsolation, isolation_scope, workspace_scope


def test_managed_pnpm_publishes_node_entry_and_workspace_caches(tmp_path, monkeypatch):
    commands = import_module("forchat.tools.run_command")
    work = tmp_path / "slice"
    runtime = work / "node_modules/.forchat-runtime"
    cli = runtime / "pnpm/bin/pnpm.cjs"
    cli.parent.mkdir(parents=True)
    cli.write_text("// fixture", encoding="utf8")
    (runtime / "node.exe").touch()
    (runtime / "inputs.sha256").touch()
    calls = []
    def record(argv, **options):
        calls.append((argv, options))
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(commands.subproc, "run", record)
    with workspace_scope(tmp_path), isolation_scope(ProjectIsolation(network="none")):
        result = commands.run_command(["pnpm", "--version"], cwd="slice")
    assert "exit=0" in result
    argv, options = calls[0]
    wrapper = cli.with_name("forchat-pnpm.js")
    assert argv == [str(runtime / "node.exe"), str(wrapper), "--version"]
    assert "require('./pnpm.cjs')" in wrapper.read_text("utf8")
    for key in ("npm_config_cache", "ELECTRON_CACHE", "ELECTRON_BUILDER_CACHE"):
        cache = tmp_path / options["env_defaults"][key]
        assert cache.is_relative_to(tmp_path) and cache.is_dir()


def test_missing_offline_vendor_fails_without_network(tmp_path, monkeypatch):
    work = tmp_path / "work"
    pkg = work / "node_modules/app-builder-lib/package.json"
    pkg.parent.mkdir(parents=True)
    pkg.write_text('{"version":"24.13.3"}', encoding="utf8")
    (work / "package.json").write_text(json.dumps({"scripts":{"build":"electron-builder --dir"}}), encoding="utf8")
    monkeypatch.setattr("forchat.electron_build_cache.download", lambda _: pytest.fail("offline HTTP request"))
    with workspace_scope(tmp_path), isolation_scope(ProjectIsolation(network="none")):
        with pytest.raises(ValueError, match="离线缓存"):
            prepare_resource_editor(work, tmp_path / "cache", ["pnpm","run","build"])
