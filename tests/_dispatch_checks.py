"""Scheduling scenarios shared by the primitive self checks."""
import pytest

from forchat.primitives import Runtime, WorkflowDef, WorkflowError
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks


def check_command_after_dispatch(tmp_path):
    raw = {"name": "dispatch-first", "entry": "lead", "workers": {
        "lead": {"role": "coordinate", "can_spawn": ["leaf"], "command_after_dispatch": True,
                 "tools": ["spawn_batch", "bash", "report"]},
        "leaf": {"role": "implement", "tools": ["report"]},
    }}
    workflow = WorkflowDef.from_dict(raw, tmp_path, known_tools={"bash"})
    restored_definition = WorkflowDef.from_dict(workflow.to_dict(), tmp_path, known_tools={"bash"})
    assert restored_definition.workers["lead"].command_after_dispatch
    invalid = workflow.to_dict()
    invalid["workers"]["leaf"]["command_after_dispatch"] = True
    with pytest.raises(WorkflowError, match="command_after_dispatch"):
        WorkflowDef.from_dict(invalid, tmp_path, known_tools={"bash"})
    command = ("bash", {"command": ["probe"]})
    report = ("report", {"summary": "complete", "verdict": "PASS"})
    responder = TemplateResponder({
        "lead": [tool_chunks([("spawn_batch", {"children": [{"template": "unknown", "task": "rejected"}]}), command]),
                 tool_chunks([("spawn_batch", {"children": [{"template": "leaf", "task": "implement"}]}), command]),
                 tool_chunks([report])],
        "leaf": [tool_chunks([report])],
    })
    advertised = []

    class Provider(FakeProvider):
        def stream(self, model, messages, tools=None):
            if "模板 lead，" in messages[0]["content"]:
                advertised.append(any(tool["function"]["name"] == "bash" for tool in tools))
            yield from super().stream(model, messages, tools)

    calls = []
    spec = {"type": "function", "function": {"name": "bash", "parameters": {}}}
    external = {"bash": (spec, lambda args: calls.append(args) or "ok")}
    runtime = Runtime(workflow, Provider(responder), tmp_path / "run", external_tools=external)
    try:
        root = runtime.start("Dispatch an independent task before invoking the command.")
        assert root.report.verdict == "PASS"
        assert advertised == [True, True, True]
        assert len(calls) == 1
        rejected, = [e for e in runtime.log.query(type="tool_rejected") if e.get("tool") == "bash"]
        assert rejected["reason"] == "dispatch_required"
    finally:
        runtime.log.close()
    restored = Runtime(workflow, FakeProvider([]), tmp_path / "run", external_tools=external)
    try:
        specs = restored._tool_specs(workflow.workers["lead"], restored.workers[root.id])
        assert "bash" in [s["function"]["name"] for s in specs]
    finally:
        restored.log.close()


def check_ready_worker() -> None:
    import runpy

    from _support import ROOT, tmpdir

    measure = runpy.run_path(str(ROOT / "examples" / "startup-case" / "benchmark.py"))["measure"]
    after = measure(tmpdir())
    assert after["first_implementation_seconds"] < after["first_accepted_artifact_seconds"] < after["service_ready_seconds"]
    assert after["service_ready_seconds"] <= after["service_dependent_start_seconds"]
    assert after["missing_reference"] == "missing-reference.png"
