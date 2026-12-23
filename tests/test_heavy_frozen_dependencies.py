import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from _support import git

from forchat import frontend_candidate
from forchat.heavy_browser import bind_candidate_browser
from forchat.heavy_node_commands import (
    bind_heavy_commands,
    fingerprint,
    managed_install,
    reuse_workbench_dependency_cache,
)
from forchat.isolation import ProjectIsolation, isolation_scope, workspace_scope

pytestmark = pytest.mark.skipif(os.name != "nt" or os.environ.get("PROCESSOR_ARCHITECTURE", "").upper() != "AMD64",
                                reason="Managed dependency cache applies to Windows x64")


def _package(path, lock=b"lockfileVersion: '9.0'\n", *, name="frozen"):
    path.mkdir()
    (path / "package.json").write_bytes(json.dumps({"name": name}).encode())
    if lock is not None:
        (path / "pnpm-lock.yaml").write_bytes(lock)
    return path


def _commit(path, *names):
    git(path, "init", "-q", "--template=")
    git(path, "config", "core.autocrlf", "false")
    git(path, "add", "--", *names)
    git(path, "-c", "user.name=ForChat Test", "-c", "user.email=test@forchat.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "freeze")


@pytest.fixture
def dependencies(monkeypatch):
    calls = []

    def install(candidate, scratch, **options):
        calls.append(options)
        if options["offline"]:
            raise ValueError("offline installer was reached")
        if options["create_lock"]:
            (candidate / "pnpm-lock.yaml").write_bytes(b"lockfileVersion: '9.0'\n")
        runtime = candidate / "node_modules" / ".forchat-runtime"
        runtime.mkdir(parents=True)
        (runtime / "node.exe").write_bytes(b"host-managed")
    monkeypatch.setattr("forchat.heavy_node_commands.prepare_windows_pnpm", install)
    return calls


def test_worker_populates_frozen_cache_and_fresh_offline_archive_reuses_it(tmp_path, dependencies, monkeypatch):
    cache = tmp_path / "host-cache"
    project = _package(tmp_path / "worker-tree")
    _commit(project, "package.json", "pnpm-lock.yaml")
    shell = bind_heavy_commands({"bash": ({}, lambda raw: "ordinary")}, project,
                                tmp_path / "run-a", frozen_cache=cache)["bash"][1]
    with isolation_scope(ProjectIsolation()), workspace_scope(project):
        response = shell(json.dumps({"command": ["pnpm", "install"]}))
    assert "exit=0" in response, response
    runtimes = list(cache.glob("*/ready/node_modules/.forchat-runtime/node.exe"))
    assert len(runtimes) == 1
    (project / "node_modules/.forchat-runtime/node.exe").write_bytes(b"worker change")
    browser = _package(tmp_path / "browser-tree")
    (browser / "tsconfig.json").write_text("{}")
    (browser / "vite.config.ts").touch()
    _commit(browser, "package.json", "pnpm-lock.yaml", "tsconfig.json", "vite.config.ts")
    real_run = frontend_candidate.subproc.run

    def run(argv, cwd, *args, **kwargs):
        node = Path(argv[0])
        if node.name != "node.exe":
            return real_run(argv, cwd, *args, **kwargs)
        assert node.read_bytes() == b"host-managed"
        assert node.stat().st_ino != runtimes[0].stat().st_ino
        if len(argv) > 3 and argv[3] == "../vite_renderer.cjs":
            assert (cwd.parent / "vite_renderer.cjs").is_file()
            node.write_bytes(b"browser change")
            (cwd.parent / "web").mkdir()
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def render(dist, cases, artifacts, rows):
        rows += [{"id": case["id"], "passed": True} for case in cases]

    monkeypatch.setattr(frontend_candidate.subproc, "run", run)
    monkeypatch.setattr("forchat.frontend_candidate_browser.verify_pages", render)
    browser_run = tmp_path / "run-b"
    browser_run.mkdir()
    (browser_run / "frontend-acceptance.json").write_text(json.dumps({
        "configs": ["tsconfig.json"], "vite_config": "vite.config.ts",
        "cases": [{"id": "entry", "route": "#/", "ready": "main", "expected": "entry renders",
                   "steps": [{"type": "evaluate", "js": "() => true", "assert": True}]}],
    }), encoding="utf8")
    audit = bind_candidate_browser({"verify_frontend_candidate": (None, None)}, browser, browser_run,
                                   frozen_cache=cache)["verify_frontend_candidate"][1]
    with isolation_scope(ProjectIsolation(network="none")), workspace_scope(browser):
        summary = json.loads(audit("{}"))
    receipt = json.loads((browser_run / summary["file"]).read_bytes())
    assert receipt["passed"], receipt
    assert "跨运行" in receipt["dependency_preparation"] and len(dependencies) == 1
    assert runtimes[0].read_bytes() == b"host-managed"


def test_changed_inputs_or_missing_lock_never_share_unfrozen_entries(tmp_path, dependencies):
    cache = tmp_path / "host-cache"
    local = tmp_path / "run" / "node-environments"
    project = _package(tmp_path / "changed-tree")
    _commit(project, "package.json", "pnpm-lock.yaml")
    (project / "package.json").write_bytes(b'{"name":"uncommitted"}')
    with isolation_scope(ProjectIsolation()), workspace_scope(project):
        managed_install(project, local, set(), frozen_cache=cache)
    generated = _package(tmp_path / "generated-tree", None)
    _commit(generated, "package.json")
    with isolation_scope(ProjectIsolation()), workspace_scope(generated):
        managed_install(generated, local, set(), frozen_cache=cache)
        managed_install(generated, local, set(), frozen_cache=cache)
    assert not cache.exists()
    assert len(dependencies) == 2 and dependencies[-1]["create_lock"]
    assert list(local.glob("*/source-key"))


@pytest.mark.parametrize("mismatch", ["package.json", "pnpm-lock.yaml", "toolchain"])
def test_cross_run_entries_require_exact_inputs_and_managed_toolchain(tmp_path, dependencies, mismatch):
    cache = tmp_path / "host-cache"
    frozen = _package(tmp_path / "frozen")
    other = _package(tmp_path / "other", name="different" if mismatch == "package.json" else "frozen",
                     lock=b"lockfileVersion: '9.0'\n# different\n" if mismatch == "pnpm-lock.yaml"
                     else b"lockfileVersion: '9.0'\n")
    with isolation_scope(ProjectIsolation()), workspace_scope(frozen):
        managed_install(frozen, tmp_path / "run-a", {"--frozen-lockfile"},
                        frozen_cache=cache, frozen_archive=True)
    toolchain = Path("custom-test-toolchain") if mismatch == "toolchain" else None
    with isolation_scope(ProjectIsolation(network="none")), workspace_scope(other):
        with pytest.raises(ValueError, match="offline installer was reached"):
            managed_install(other, tmp_path / "run-b", {"--frozen-lockfile"}, toolchain=toolchain,
                            frozen_cache=cache, frozen_archive=True)
    assert len(dependencies) == 2 and dependencies[-1]["offline"]


def test_packaging_reuses_prepared_shared_cache_but_refuses_a_foreign_source_key(tmp_path, dependencies):
    shared = tmp_path / "host-cache"
    tree = _package(tmp_path / "candidate")
    _commit(tree, "package.json", "pnpm-lock.yaml")
    manifest = (tree / "package.json").read_bytes()
    lock = (tree / "pnpm-lock.yaml").read_bytes()
    with isolation_scope(ProjectIsolation()), workspace_scope(tree):
        managed_install(tree, tmp_path / "first-run", set(), frozen_cache=shared)

    local = tmp_path / "package-run"
    target = local / fingerprint(manifest, lock)
    foreign = local / ("a" * 64) / "ready"
    foreign.parent.mkdir(parents=True)
    _package(foreign, lock, name="wrong-package")
    target.mkdir()
    (target / "source-key").write_text(foreign.parent.name, encoding="ascii")
    with isolation_scope(ProjectIsolation(network="none")), workspace_scope(tree):
        with pytest.raises(ValueError, match="冻结依赖未就绪"):
            reuse_workbench_dependency_cache(tree, local, frozen_cache=None, toolchain=None,
                                             deadline=time.monotonic() + 10)
        assert not (target / "ready").exists()
        reuse_workbench_dependency_cache(tree, local, frozen_cache=shared, toolchain=None,
                                         deadline=time.monotonic() + 10)
    assert (target / "ready/package.json").read_bytes() == manifest
    assert (target / "ready/node_modules/.forchat-runtime/node.exe").read_bytes() == b"host-managed"
    assert len(dependencies) == 1
