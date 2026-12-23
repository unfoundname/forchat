from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

from test_worker_workflow_contracts import _workflow


def test_environment_readiness_requires_a_real_authorized_frozen_probe_on_one_owner(tmp_path):
    workflow = _workflow("heavy").select_part("delivery")
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "pyproject.toml").write_text("[project]\nname = 'toolchain-probe'\n", encoding="utf-8")
    initialize_snapshot_repository(workspace.root)
    factory = GitWorktreeFactory(workspace.root, workspace.root / ".worktrees")
    python_probe = ["python", "-c", "import sys; print(sys.version)"]
    case = {
        "name": "toolchain",
        "setup": "Probe the interpreter from the assigned checkout.",
        "expected": "Python executes the expression and prints its version.",
        "command": python_probe,
        "inputs": ["pyproject.toml"],
        "timeout_seconds": 30,
    }
    assignment = {
        "template": "environment", "dedupe_key": "owner:environment",
        "task": "Prove Python readiness", "acceptance_cases": [case], "wait": True,
    }
    bad_owner = {**assignment, "dedupe_key": "owner:other"}
    bad_case = {**assignment, "acceptance_cases": [{**case, "command": ["python", "--version"]}]}
    signed = tool_chunks([("report", {"verdict": "PASS", "summary": "Readiness confirmed."})])
    root_steps = [tool_chunks([("spawn", args)]) for args in (bad_owner, bad_case, assignment, assignment)]
    scripts = {
        workflow.entry: [*root_steps, signed],
        "environment": [
            signed,
            tool_chunks([("bash", {"command": ["git", "--version"]})]),
            tool_chunks([("bash", {"command": python_probe})]),
            signed,
        ],
    }
    runtime = Runtime(workflow, FakeProvider(TemplateResponder(scripts)), tmp_path / "run",
                      workspace=workspace, worktree_factory=factory, external_tools=build(),
                      guard=Policy(workspace.root).check)
    try:
        root = runtime.start("Check the assigned environment.")
        assert root.report.verdict == "FAIL"
        owner, = [worker for worker in runtime.workers.values() if worker.template == "environment"]
        assert owner.parent_id == root.id
        assert owner.report.verdict == "PASS"
        assert owner.delivery == 1
        receipt = owner.report.stage_receipts["toolchain"]
        assert receipt["exit_code"] == 0
        assert list(receipt["inputs"]) == [owner.dispatch_preflight["slice_checkout"] + "/pyproject.toml"]
        events = list(runtime.log.iter_events())
        assert any(event["type"] == "report_rejected" and event["worker_id"] == root.id
                   and event["reason"] == "required_review" for event in events)
        assert sum(event["type"] == "acceptance_case_passed" and event.get("case") == "toolchain" for event in events) == 1
        assert any(event["type"] == "report_rejected" and event["worker_id"] == owner.id for event in events)
        assert any(event["type"] == "acceptance_case_blocked" and event["worker_id"] == owner.id for event in events)
        assert any(event["type"] == "spawn_rejected" and event["reason"] == "reserved_owner_key" for event in events)
        assert any(event["type"] == "spawn_rejected" and "command_scope" in event.get("detail", "") for event in events)
        results = list(runtime.log.iter_events("tools"))
        assert any(event["type"] == "tool_result" and event.get("worker_id") == owner.id
                   and event.get("tool") == "bash" and "stdout:" in event["result"]
                   and "exit=0" in event["result"] for event in results)
    finally:
        runtime.log.close()
