"""Exercise the package-only acceptance scope without starting any installer."""
from __future__ import annotations

import json

import pytest
from test_heavy_installed_release import _script, _workbench_package
from test_heavy_installed_release import setup_heavy as setup_heavy
from test_worker_workflow_contracts import _workflow

from forchat import heavy_installed_release
from forchat.primitives import Runtime, RunWorkspace
from forchat.providers import FakeProvider
from forchat.tool_bridge import build


def _pin_package_only(fixture):
    _, profile, directory, definition = fixture
    policy = profile / "project-tasks/default/release-acceptance.json"
    policy.write_text('{"mode":"package-only"}', encoding="utf8")
    heavy_installed_release.pin_installed_release(directory, definition, (profile, "default"))
    return policy


def test_package_only_is_frozen_per_run_and_preserves_the_default(setup_heavy):
    _, profile, directory, definition = setup_heavy
    old_run = directory.parent / "older-installed-run"
    old_run.mkdir()
    heavy_installed_release.pin_installed_release(old_run, definition, (profile, "default"))
    policy = _pin_package_only(setup_heavy)
    policy.unlink()
    frozen = json.loads((directory / "installed-release-requirement.json").read_text(encoding="utf8"))
    older = json.loads((old_run / "installed-release-requirement.json").read_text(encoding="utf8"))
    assert frozen == {"profile": str(profile), "project_id": "default", "mode": "package-only"}
    assert older == {"profile": str(profile), "project_id": "default"}


@pytest.mark.parametrize("root_checkout", [False, True])
def test_package_only_accepts_the_real_verified_package_and_rechecks_on_publication(setup_heavy, root_checkout):
    source, profile, directory, definition = setup_heavy
    if root_checkout:
        definition = _workflow("heavy")
    _pin_package_only((source, profile, directory, definition))
    runtime = Runtime(definition, FakeProvider(_script()), directory, workspace=RunWorkspace.at(source),
                      external_tools=build())
    try:
        installer, digest = _workbench_package(runtime, profile, root_checkout=root_checkout)
        heavy_installed_release.attach_installed_release(runtime)
        root = runtime.start("Review the package and check the candidate.")
        assert root.report.verdict == "PASS"
        reviewer, = [worker for worker in runtime.workers.values() if worker.template == "final_verify"]
        assert reviewer.report.verdict == "PASS"
        assert not runtime.log.query(type="installed_release_verified")
        assert not runtime.log.query(type="installed_case")
        signed, = runtime.log.query(type="package_release_verified")
        assert signed["installer_sha256"] == digest and signed["worker_id"] == root.id
        root_view = {"id": root.id, "delivery": root.delivery}
        heavy_installed_release.require_installed_release(directory, definition, root_view)
        installer.write_bytes(b"changed after package signoff")
        with pytest.raises(ValueError, match="与本轮验包摘要不一致"):
            heavy_installed_release.require_installed_release(directory, definition, root_view)
    finally:
        runtime.log.close()


@pytest.mark.parametrize("package_state", ["missing", "wrong-digest", "no-inspection"])
def test_package_only_does_not_skip_workbench_proof(setup_heavy, package_state):
    source, profile, directory, definition = setup_heavy
    _pin_package_only(setup_heavy)
    runtime = Runtime(definition, FakeProvider(_script()), directory, workspace=RunWorkspace.at(source),
                      external_tools=build())
    try:
        if package_state != "missing":
            _workbench_package(runtime, profile, wrong_verify=package_state == "wrong-digest",
                               omit_inspection=package_state == "no-inspection")
        heavy_installed_release.attach_installed_release(runtime)
        root = runtime.start("Review the package and check the candidate.")
        assert runtime.workers["n002-final_verify"].report.verdict == "PASS"
        assert root.report.verdict != "PASS"
        rejected, = runtime.log.query(type="report_rejected", worker_id=root.id)
        assert rejected["reason"] == "root_signoff" and "打包与验包回执" in rejected["error"]
        assert not runtime.log.query(type="package_release_verified")
    finally:
        runtime.log.close()


def test_malformed_project_release_scope_fails_instead_of_falling_back_to_install(setup_heavy):
    _, profile, directory, definition = setup_heavy
    policy = profile / "project-tasks/default/release-acceptance.json"
    policy.write_text('{"mode":"package"}', encoding="utf8")
    with pytest.raises(ValueError, match="项目宿主交付范围不可读或无效"):
        heavy_installed_release.pin_installed_release(directory, definition, (profile, "default"))
    assert not (directory / "installed-release-requirement.json").exists()
