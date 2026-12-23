"""Heavy packaging can require real package checks without admitting installation."""
from types import SimpleNamespace

import pytest

from forchat import heavy_native_review
from forchat.tool_bridge import build
from heavy_topology_fixtures import legacy_heavy
from test_worker_workflow_contracts import _workflow


@pytest.mark.parametrize("part", ["full", "delivery", "legacy"])
def test_package_only_keeps_package_and_independent_review_without_installing(part, monkeypatch):
    definition = legacy_heavy() if part == "legacy" else _workflow("heavy")
    if part == "delivery":
        definition = definition.select_part("delivery")
    runtime = SimpleNamespace(wf=definition, external=build())

    def unexpected_installation(*_args, **_kwargs):
        pytest.fail("The package-only workflow must not bind an installation executor")

    monkeypatch.setattr(heavy_native_review, "registered", unexpected_installation)
    native_tools = {"freeze_installer", "verify_installed", "inspect_acceptance"}
    assert native_tools <= runtime.external.keys()
    build_template = definition.entry if part == "full" else "workbench"
    original_stages = definition.workers[build_template].owner_stages["owner:build"]
    assert "smoke" in original_stages

    heavy_native_review.attach_native_review(runtime, None, unexpected_installation, package_only=True)

    workers = runtime.wf.workers
    assert not native_tools.intersection(runtime.external)
    for name in {definition.entry, "delivery_lead", "workbench", "final_verify"}:
        if name in workers:
            assert "本轮仅出包和验包" in workers[name].role
    for template in workers.values():
        assert not native_tools.intersection(template.tools)
        assert "installed_verify" not in template.can_spawn
    assert workers[build_template].owner_stages["owner:build"] == {
        stage: dependencies for stage, dependencies in original_stages.items() if stage != "smoke"
    }
    assert workers["final_verify"].require_checks
    assert "code_reviewer" in workers["final_verify"].can_spawn
    assert any("final_verify" in template.can_spawn for template in workers.values())
