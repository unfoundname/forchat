import json
import os
import tarfile
from hashlib import sha256

import pytest
from test_project_worktree_delivery import git, init_repo

from forchat.heavy_node_commands import bind_heavy_commands
from forchat.isolation import ProjectIsolation, isolation_scope
from forchat.node_check_environment import _install_script_npm, _respect_copy_import
from forchat.process_environment import launch_environment
from forchat.worktree import GitWorktreeFactory


def test_managed_importer_honors_copy_for_build_script_packages(tmp_path):
    (tmp_path / "dist").mkdir()
    (tmp_path / "package.json").write_text('{"version":"9.15.9"}', encoding="utf8")
    entry = tmp_path / "dist/pnpm.cjs"
    original = b'function importer(packageImportMethod) { switch (packageImportMethod ?? "auto") {} }'
    worker = tmp_path / "dist/worker.js"
    for bundle in (entry, worker):
        bundle.write_bytes(original)
    assert _respect_copy_import(tmp_path) == {entry: original, worker: original}
    for bundle in (entry, worker):
        assert b'FORCHAT_PNPM_COPY_ONLY === "1" ? "copy"' in bundle.read_bytes()


def test_project_script_has_a_real_npm_entry_in_offline_environment(tmp_path):
    nm = tmp_path / "node_modules"
    runner = nm / ".forchat-runtime"
    runner.mkdir(parents=True)
    cli = tmp_path / "cli.js"
    cli.write_text("console.log(process.argv.slice(2))", encoding="utf8")
    with tarfile.open(tmp_path / "npm-10.9.2.tgz", "w:gz") as archive:
        archive.add(cli, arcname="package/bin/npm-cli.js")
    _install_script_npm({"scripts": {"build": "npm run build:renderer && tsc"}},
                        nm, runner, offline=True, toolchain=tmp_path)
    assert (runner / "npm/package/bin/npm-cli.js").read_bytes() == cli.read_bytes()
    shim = (nm / ".bin/npm.cmd").read_text("ascii")
    assert "npm-cli.js" in shim and "node.exe" in shim and "%*" in shim


def test_stale_checkout_and_orphan_survive_dispatch(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "tracked").write_text("base")
    init_repo(repo, "tracked")
    factory = GitWorktreeFactory(repo, repo / ".worktrees")
    slot = factory.target_root / "a"
    factory.ensure_slice(slot, repo)
    (slot / "tracked").write_text("worker edit")
    git(slot, "-c", "user.name=QA", "-c", "user.email=q@example.org", "commit", "-qam", "worker change")
    branch = factory.branch(slot)
    head = factory.revision(slot)
    (slot / "tracked").write_text("pending edit")
    (slot / "notes").write_text("untracked")
    git(repo, "-c", "user.name=QA", "-c", "user.email=q@example.org", "commit", "--allow-empty", "-qm", "advance")
    fresh = factory.available_slice(slot, repo)
    orphan = "forchat/" + sha256(os.fsencode(fresh)).hexdigest()[:20]
    git(repo, "branch", orphan, head)
    retained = []
    chosen = factory.available_slice(slot, repo, retained)
    factory.ensure_slice(chosen, repo)
    assert factory.revision(chosen) == factory.revision(repo)
    assert factory.revision(repo, branch) == factory.revision(repo, orphan) == head
    assert (slot / "tracked").read_text() == "pending edit" and (slot / "notes").read_text() == "untracked"
    assert len(retained) == 2 and retained[0]["dirty"]


def test_install_cache_and_lock_are_shared_but_worker_files_are_not(tmp_path, monkeypatch):
    calls = []
    def install(candidate, scratch, **opts):
        calls.append(opts)
        (candidate / "pnpm-lock.yaml").write_text("resolved")
        folder = candidate / "node_modules/.forchat-runtime"
        folder.mkdir(parents=True)
        (folder / "node.exe").write_text("tool")
    monkeypatch.setattr("forchat.heavy_node_commands.prepare_windows_pnpm", install)
    tool = bind_heavy_commands({"bash":({}, lambda args:"ordinary")}, tmp_path, tmp_path/"run")["bash"][1]
    for name in ("a","b"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "package.json").write_text('{"dependencies":{}}')
        if name == "b":
            (folder/"pnpm-lock.yaml").write_text("resolved")
        result = tool(json.dumps({"cwd":name, "command":["pnpm","install"]}))
        assert "exit=0" in result, result
        assert (folder/"node_modules/.forchat-runtime/node.exe").read_text() == "tool"
        (folder/"node_modules/.forchat-runtime/node.exe").write_text("changed")
    assert len(calls)==1 and calls[0]["create_lock"]
    assert tool(json.dumps({"command":["pnpm","add","ws"]}))=="ordinary"


def test_direct_node_tools_share_locked_dependencies_and_keep_command_forms(tmp_path, monkeypatch):
    installs, invoked = [], []
    scripts = ("node_modules/vitest/vitest.mjs", "node_modules/typescript/bin/tsc", "node_modules/vite/bin/vite.js")
    def install(candidate, scratch, **opts):
        installs.append(opts)
        assert not opts["create_lock"]
        runtime = candidate / "node_modules/.forchat-runtime"
        runtime.mkdir(parents=True)
        (runtime / "node.exe").write_text("managed")
        for item in scripts:
            path = candidate / item
            path.parent.mkdir(parents=True)
            path.write_text(item)
    monkeypatch.setattr("forchat.heavy_node_commands.prepare_windows_pnpm", install)
    def ordinary(raw):
        args = json.loads(raw)
        cwd = tmp_path / args["cwd"]
        runtime = cwd / "node_modules/.forchat-runtime"
        with launch_environment(cwd, 30) as environment:
            assert environment["PATH"].split(os.pathsep)[0] == str(runtime)
            assert environment["NODE_OPTIONS"].endswith(" --preserve-symlinks")
            assert "--import=data:text/javascript" in environment["NODE_OPTIONS"]
        assert (runtime / "inputs.sha256").is_file()
        invoked.append(args["command"])
        return "ordinary"
    bound = bind_heavy_commands({"bash": ({}, ordinary)}, tmp_path, tmp_path / "run")["bash"][1]
    commands = [
        ("one", "node node_modules/vitest/vitest.mjs run src/renderer/src/pages/chat --reporter=basic 2>&1 | Select-Object -Last 25"),
        ("two", ["node", "node_modules/typescript/bin/tsc", "--noEmit", "-p", "tsconfig.web.json"]),
        ("one", "node ./node_modules/typescript/bin/tsc --noEmit -p tsconfig.web.json"),
        ("one", 'node --preserve-symlinks "node_modules/vite/bin/vite.js" --version'),
        ("one", '["node","node_modules/vite/bin/vite.js","--version"]'),
    ]
    for name in ("one", "two"):
        tree = tmp_path / name
        tree.mkdir()
        (tree / "package.json").write_text('{"dependencies":{}}')
        (tree / "pnpm-lock.yaml").write_text("locked")
    with isolation_scope(ProjectIsolation()):
        for name, command in commands:
            assert bound(json.dumps({"cwd": name, "command": command})) == "ordinary"
    assert len(installs) == 1
    assert invoked == [command for _, command in commands]


def test_direct_node_preparation_requires_lock_and_matching_existing_environment(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("unfrozen or mismatched inputs reached pnpm")
    monkeypatch.setattr("forchat.heavy_node_commands.prepare_windows_pnpm", unexpected)
    bound = bind_heavy_commands({"bash": ({}, lambda raw: "original")}, tmp_path, tmp_path / "run")["bash"][1]
    (tmp_path / "package.json").write_text("{}")
    command = {"command": ["node", "node_modules/vitest/vitest.mjs", "run"]}
    with isolation_scope(ProjectIsolation()):
        assert "缺少冻结的 pnpm-lock.yaml" in bound(json.dumps(command))
        assert bound(json.dumps({"command": "node index.js | Select-Object -Last 1"})) == "original"
        assert bound(json.dumps({"command": ["node", "node_modules/unknown/cli.js"]})) == "original"
        (tmp_path / "pnpm-lock.yaml").write_text("locked")
        (tmp_path / "node_modules").mkdir()
        assert "未匹配的 node_modules" in bound(json.dumps(command))


@pytest.mark.skipif(os.name != "nt", reason="Managed Node preparation is Windows-specific")
def test_frozen_python_check_prepares_declared_package_before_execution(tmp_path, monkeypatch):
    installs, checked = [], []
    folder = tmp_path / ".worktrees/page"
    folder.mkdir(parents=True)
    (folder / "package.json").write_text("{}", encoding="utf8")
    (folder / "pnpm-lock.yaml").write_text("immutable-lock", encoding="utf8")

    def install(candidate, scratch, **opts):
        installs.append(opts)
        assert not opts["create_lock"]
        runtime = candidate / "node_modules/.forchat-runtime"
        runtime.mkdir(parents=True)
        (runtime / "node.exe").write_text("managed", encoding="utf8")
        vite = candidate / "node_modules/vite/bin/vite.js"
        vite.parent.mkdir(parents=True)
        vite.touch()

    def check(raw):
        args = json.loads(raw)
        checked.append(args)
        if len(args["baseline_files"]) == 2:
            assert (folder / "node_modules/vite/bin/vite.js").is_file()
        return "checked"

    monkeypatch.setattr("forchat.heavy_node_commands.prepare_windows_pnpm", install)
    bound = bind_heavy_commands({"run_checks": ({}, check)}, tmp_path, tmp_path / "run")["run_checks"][1]
    args = {"checks": [{"script": ".worktrees/page/checks/frontend_acceptance.py"}],
            "baseline_files": [".worktrees/page/package.json"]}
    with isolation_scope(ProjectIsolation(network="none")):
        assert bound(json.dumps(args)) == "checked" and not installs
        args["baseline_files"].append(".worktrees/page/pnpm-lock.yaml")
        assert bound(json.dumps(args)) == "checked"
        assert bound(json.dumps(args)) == "checked"
    assert len(installs) == 1 and installs[0]["offline"]
    assert len(checked) == 3 and (folder / "pnpm-lock.yaml").read_text() == "immutable-lock"
