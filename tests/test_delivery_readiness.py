"""Delivery ordering and replay must preserve actual producer authority."""

from types import SimpleNamespace

import pytest

from forchat.workflows.delivery.delivery_commands import _history, _update_offers, merged_commands

BUILD = ["npm", "run", "build"]
RELEASE = ["npm", "run", "release"]
INSTALL = ["npm", "ci"]
VERIFY = ["node", "scripts/verify.mjs"]


def test_one_producer_can_extend_its_own_previous_promise_without_losing_any_outputs():
    old = [{"command": BUILD, "outputs": ["view", "main", "preload"], "inputs": ["docs/help.md"]}]
    shorter = [{"command": BUILD, "outputs": ["view", "main"]}]
    new = [{"command": BUILD, "outputs": ["view", "main", "native"]}]
    changed = _update_offers(_update_offers(old, shorter), new)
    (combined,) = merged_commands([*changed, *shorter])
    assert set(combined.outputs) == {"view", "main", "preload", "native"}
    assert combined.inputs == ("docs/help.md",)
    assert old[0]["outputs"] == ["view", "main", "preload"] and new[0]["outputs"] == ["view", "main", "native"]
    with pytest.raises(ValueError, match="冲突"):
        merged_commands(old + new)


def test_unrelated_owner_cannot_invent_a_broader_build_or_weaken_a_pinned_output():
    first = {"command": BUILD, "outputs": ["one"]}
    second = {"command": BUILD, "outputs": ["two"]}
    with pytest.raises(ValueError, match="冲突"):
        merged_commands([first, second])
    with pytest.raises(ValueError, match="冲突"):
        merged_commands(
            [first, {"command": BUILD, "outputs": [{"path": "one", "sha256": "1" * 64}], "reuse_outputs": True}]
        )


def test_install_is_presented_before_any_build_even_if_the_report_arrived_last():
    commands = merged_commands([BUILD, RELEASE, VERIFY, INSTALL])
    assert [list(x.argv) for x in commands] == [INSTALL, BUILD, RELEASE, VERIFY]


def proof(argv, outputs=None, passed=True):
    return {
        "type": "tool_result",
        "worker_id": "root",
        "delivery": 1,
        "passed": passed,
        "delivery_command": {
            "argv": argv,
            "commit": "tip",
            "outputs": outputs or {},
            "missing": [],
            "exit_code": 0 if passed else 1,
        },
    }


def history(events):
    runtime = SimpleNamespace(log=SimpleNamespace(iter_events=lambda: iter(events)))
    worker = SimpleNamespace(id="root", delivery=1, dispatch_preflight={"integration_base": "tip"})
    return _history(runtime, worker, ())[-1]


@pytest.mark.parametrize("passed", [True, False])
def test_clean_install_after_build_invalidates_the_staged_native_binary_and_downstream_receipts(passed):
    stages = [proof(BUILD, {"dist/app.js": "d"}), proof(RELEASE, {"release/app.zip": "a"}), proof(VERIFY)]
    assert set(history(stages)) == {tuple(BUILD), tuple(RELEASE), tuple(VERIFY)}
    after = history([*stages, proof(INSTALL, {"node_modules/.package-lock.json": "same"}, passed)])
    assert set(after) == {tuple(INSTALL)}
    assert bool(after[tuple(INSTALL)]) is passed


def test_a_background_build_started_before_reinstall_cannot_revalidate_the_environment():
    before = {
        "type": "background_started",
        "worker_id": "root",
        "delivery": 1,
        "job_id": "building",
        "tool_call_id": "run",
        "tool": "bash",
        "command": "npm run build",
    }
    later = {**proof(BUILD, {"dist/app.js": "a"}), "tool_call_id": "run", "job_id": "building"}
    assert tuple(BUILD) not in history([before, proof(INSTALL), later])
    assert tuple(BUILD) in history([proof(INSTALL), before, later])


def test_old_partial_never_hides_setup_or_build_from_the_current_plan(tmp_path):
    from test_requirement_plan import _workflow

    from forchat.primitives import WorkerInstance
    from forchat.primitives.types import Report
    from forchat.workflows.delivery.delivery_commands import delivery_plan

    root = WorkerInstance("lead", "root", "deliver", dispatch_preflight={"integration_base": "tip"})
    ready = WorkerInstance(
        "producer",
        "work",
        "build",
        parent_id=root.id,
        status="done",
        dispatch_preflight={"slice_checkout": "a"},
    )
    ready.report = Report(
        ready.id,
        "done",
        "ready",
        slice_revision={"head": "tip"},
        delivery_commands=[{"command": BUILD, "outputs": ["dist/app.js"]}, INSTALL],
    )
    missing = WorkerInstance(
        "missing",
        "work",
        "check",
        parent_id=root.id,
        status="failed",
        dispatch_preflight={"slice_checkout": "b", "work_id": "root/verify"},
    )
    missing.report = Report(missing.id, "failed", "contract needed", verdict="FAIL")
    rt = SimpleNamespace(
        wf=_workflow(),
        workers={w.id: w for w in (root, ready, missing)},
        workspace=SimpleNamespace(root=tmp_path),
        log=SimpleNamespace(iter_events=lambda: ()),
        _followups={},
        _futures={},
    )
    plan = delivery_plan(rt, root)
    assert plan.work_pending and plan.pending
    assert plan.pending.index('"ci"') < plan.pending.index('"build"')
    assert "missing" in plan.outstanding and "missing" in plan.pending
    assert not plan.output_proofs and not plan.reusable


def test_same_owner_never_retires_a_historical_promise_by_omitting_it():
    baseline = [{"command": BUILD, "outputs": ["old", "current"]}, VERIFY]
    updated = _update_offers(baseline, [{"command": BUILD, "outputs": ["current", "extra"]}])
    assert _update_offers(updated, []) == updated
    assert set(next(c.outputs for c in merged_commands(updated) if c.argv == tuple(BUILD))) == {
        "current",
        "old",
        "extra",
    }
