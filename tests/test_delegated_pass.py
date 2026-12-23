"""An optional delegation binds each independent assignment to its signer's PASS."""
from threading import Event

import pytest
from test_required_review import follow, report

from forchat.primitives import Runtime, WorkflowDef, WorkflowError
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks


def definition(base, **signer_options):
    return WorkflowDef.from_dict({
        "name": "independent-scopes", "entry": "signer", "limits": {"max_concurrent": 3},
        "workers": {
            "signer": {
                "role": "Sign the agreed scopes.", "tools": ["report", "spawn", "send_worker", "wait_workers"],
                "can_spawn": ["review"], **signer_options,
            },
            "review": {"role": "Verify the assigned scope.", "tools": ["report"]},
        },
    }, base)


def assign(task, *, wait=True):
    return tool_chunks([("spawn", {"template": "review", "task": task, "wait": wait})])


def exercise_delegated_pass(base):
    """Same failed child: old snapshots keep the old signer's discretion; opt-in is binding."""
    for enabled in (False, True):
        options = {"require_delegated_pass": True} if enabled else {}
        original = definition(base, **options)
        snapshot = original.to_dict()
        frozen = WorkflowDef.from_dict(snapshot, base)
        assert frozen.workers["signer"].require_delegated_pass is enabled
        if not enabled:
            assert "require_delegated_pass" not in snapshot["workers"]["signer"]
        runtime = Runtime(frozen, FakeProvider(TemplateResponder({
            "signer": [assign("Verify the export."), report(), report("FAIL")],
            "review": [report("FAIL")],
        })), base / str(enabled))
        try:
            signer = runtime.start("Sign the candidate")
            assert signer.report.verdict == ("FAIL" if enabled else "PASS")
            assert len(runtime.log.query(type="report_rejected", worker_id=signer.id)) == int(enabled)
        finally:
            runtime.log.close()


def test_no_delegation_needed_and_gate_requires_a_boolean(tmp_path):
    runtime = Runtime(definition(tmp_path, require_delegated_pass=True), FakeProvider([report()]), tmp_path / "run")
    try:
        assert runtime.start("Verify this scope directly.").report.verdict == "PASS"
        assert len(runtime.workers) == 1
    finally:
        runtime.log.close()
    for invalid in ("true", 1, None):
        with pytest.raises(WorkflowError, match="require_delegated_pass"):
            definition(tmp_path, require_delegated_pass=invalid)
    with pytest.raises(WorkflowError, match="require_delegated_pass"):
        definition(tmp_path, require_delegated_pass=True, can_spawn=[])


def test_later_passing_scope_cannot_cover_failed_sibling(tmp_path):
    first = "n002-review"
    script = TemplateResponder({
        "signer": [assign("Verify imports."), assign("Verify exports."), report(), follow(first), report()],
        "review": [report("FAIL"), report(), report()],
    })
    runtime = Runtime(definition(tmp_path, require_delegated_pass=True), FakeProvider(script), tmp_path / "run")
    try:
        signer = runtime.start("Review both scopes and continue the owner of the unresolved scope.")
        rejected, = runtime.log.query(type="report_rejected", worker_id=signer.id)
        assert first in rejected["error"]
        assert signer.report.verdict == "PASS"
        assert runtime.workers[first].delivery == 2
        assert runtime.workers["n003-review"].delivery == 1
    finally:
        runtime.log.close()


def test_pending_scope_prevents_early_signoff(tmp_path):
    release = Event()
    child = "n002-review"
    script = TemplateResponder({
        "signer": [assign("Verify exports.", wait=False), report(),
                   tool_chunks([("wait_workers", {"worker_ids": [child]})]), report()],
        "review": [report()],
    })

    def respond(messages):
        if "模板 review，" in messages[0]["content"]:
            assert release.wait(10)
        elif script.counters.get("signer") == 2:
            release.set()
        return script(messages)

    runtime = Runtime(definition(tmp_path, require_delegated_pass=True), FakeProvider(respond), tmp_path / "run")
    try:
        signer = runtime.start("Wait for the outstanding scope.")
        rejected, = runtime.log.query(type="report_rejected", worker_id=signer.id)
        assert child in rejected["error"]
        assert signer.report.verdict == "PASS"
    finally:
        release.set()
        runtime.log.close()


@pytest.mark.parametrize("replace_signer", [False, True])
def test_results_returned_after_signoff_need_new_signer_delivery(tmp_path, replace_signer):
    raw = definition(tmp_path, require_delegated_pass=True).to_dict()
    raw["entry"] = "root"
    raw["workers"]["root"] = {
        "role": "Release the candidate once signed.", "required_review": "signer", "can_spawn": ["signer"],
        "tools": ["spawn", "report", "send_worker", "wait_workers"],
    }
    signer = "n004-signer" if replace_signer else "n002-signer"
    reviewer = "n003-review"
    start = tool_chunks([("spawn", {"template": "signer", "task": "Check the import.", "wait": True})])
    provider = FakeProvider(TemplateResponder({
        "root": [start, *([start] if replace_signer else []),
                 follow(reviewer), report(), follow(signer), report()],
        "signer": [assign("Check import output."), report(), report(), report()],
        "review": [report(), report()],
    }))
    runtime = Runtime(WorkflowDef.from_dict(raw, tmp_path), provider, tmp_path / "run")
    try:
        root = runtime.start("Deliver after the latest check.")
        rejection, = runtime.log.query(type="report_rejected", worker_id=root.id)
        assert rejection["reason"] == "required_review"
        assert root.report.verdict == "PASS"
        assert runtime.workers[signer].delivery == runtime.workers[reviewer].delivery == 2
    finally:
        runtime.log.close()
