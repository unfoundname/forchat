"""Workflow-owned check arguments and the receipt that unlocks the next worker."""
import json

import pytest

from forchat.check_specs import DEFAULT_CHECK_TIMEOUT
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build


@pytest.fixture
def acceptance_run(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    for path, value in {
        "candidate.txt": "approved",
        "reference.txt": "approved",
        "verify.py": (
            "from pathlib import Path\n"
            "assert Path('candidate.txt').read_bytes() == Path('reference.txt').read_bytes()\n"
            "print('matched the reference')\n"
        ),
    }.items():
        (workspace.root / path).write_text(value, encoding="utf-8")
    scope = {"checks": [{"name": "Compare approved files", "script": "verify.py"}],
             "baseline_files": ["reference.txt"], "candidate_files": ["candidate.txt"]}
    acceptance = {**scope, "timeout_seconds": 60}
    intake = workspace.root / "intake.json"
    intake.write_text(json.dumps({"acceptance": acceptance}), encoding="utf-8")
    source = {"path": "intake.json", "key": "acceptance"}
    tools = build()
    runtimes = []

    def make_runtime(responder, *, entry="lead"):
        workflow = WorkflowDef.from_dict({
            "name": "fixed-acceptance", "entry": entry, "limits": {"shared_workspace": True},
            "workers": {
                "lead": {"role": "coordinate", "can_spawn": ["verification", "legacy", "integration"],
                         "tools": ["spawn", "read_worker_report", "report"]},
                "verification": {"role": "verify", "tools": ["run_checks", "report"],
                                 "require_checks": True, "check_scope_source": source},
                "legacy": {"role": "verify", "tools": ["run_checks", "report"],
                           "require_checks": True, "check_scope": scope},
                "integration": {"role": "use approved candidate", "tools": ["report"],
                                "require_check_receipt": True, "check_scope_source": source},
            },
        }, tmp_path, known_tools=set(tools))
        runtime = Runtime(workflow, FakeProvider(responder), tmp_path / "run", workspace=workspace,
                          external_tools=tools, guard=Policy(workspace.root).check)
        runtimes.append(runtime)
        return runtime

    yield acceptance, intake, make_runtime
    for runtime in runtimes:
        runtime.log.close()


def executed_check_arguments(runtime, worker_id):
    return [event["arguments"] for event in runtime.log.iter_events("tools")
            if event["type"] == "tool_call" and event["worker_id"] == worker_id
            and event.get("tool") == "run_checks"]


@pytest.mark.parametrize("use_default_timeout", [False, True])
def test_fixed_verifier_runs_workflow_arguments_when_model_omits_them(acceptance_run, use_default_timeout):
    acceptance, intake, make_runtime = acceptance_run
    if use_default_timeout:
        acceptance = {key: value for key, value in acceptance.items() if key != "timeout_seconds"}
        intake.write_text(json.dumps({"acceptance": acceptance}), encoding="utf-8")
    runtime = make_runtime([
        tool_chunks([("run_checks", {"timeout_seconds": 1})]),
        tool_chunks([("run_checks", {})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "checked", "include_check_receipt": True})]),
    ], entry="verification")

    worker = runtime.start("Check the candidate with the workflow configuration.")

    replies = [item["content"] for item in runtime.provider.seen[-1] if item["role"] == "tool"]
    assert "工作流验收声明" in replies[0]
    assert replies[1].startswith("验收总结果：PASS\n")
    expected = {"timeout_seconds": DEFAULT_CHECK_TIMEOUT, **acceptance}
    assert executed_check_arguments(runtime, worker.id) == [expected]
    frozen = json.loads((runtime.dir / "check-scopes.json").read_text(encoding="utf-8"))
    assert frozen["verification"]["scope"] == expected
    assert worker.report.verdict == "PASS" and worker.report.check_receipt
    assert worker.check_receipt.timeout == acceptance.get("timeout_seconds", DEFAULT_CHECK_TIMEOUT)


def test_verifier_keeps_the_declaration_frozen_before_workers_start(acceptance_run):
    acceptance, intake, make_runtime = acceptance_run

    def respond(messages):
        if any(item["role"] == "tool" for item in messages):
            return tool_chunks([("report", {"verdict": "PASS", "summary": "checked",
                                           "include_check_receipt": True})])
        edited = {**acceptance, "timeout_seconds": 600}
        intake.write_text(json.dumps({"acceptance": edited}), encoding="utf-8")
        return tool_chunks([("run_checks", {})])

    runtime = make_runtime(respond, entry="verification")
    worker = runtime.start("Verify the run's original declaration.")

    assert executed_check_arguments(runtime, worker.id) == [acceptance]
    assert worker.report.verdict == "PASS" and worker.report.check_receipt


@pytest.mark.parametrize("producer", ["legacy", "verification"])
def test_integration_matches_receipt_to_workflow_not_just_dispatch_request(acceptance_run, producer):
    acceptance, _, make_runtime = acceptance_run
    source = {"worker_id": f"n002-{producer}"}
    published = []
    received = []

    def respond(messages):
        prompt = messages[0]["content"]
        replies = [item["content"] for item in messages if item["role"] == "tool"]
        if f"模板 {producer}，" in prompt:
            if not replies:
                args = {**acceptance, "timeout_seconds": 600} if producer == "legacy" else {}
                return tool_chunks([("run_checks", args)])
            return tool_chunks([("report", {"verdict": "PASS", "summary": "checked",
                                           "include_check_receipt": True})])
        if "模板 integration，" in prompt:
            received.append(prompt)
            return tool_chunks([("report", {"verdict": "PASS", "summary": "integrated"})])
        if not replies:
            return tool_chunks([("spawn", {"template": producer, "task": "Verify", "wait": True})])
        if len(replies) == 1:
            return tool_chunks([("read_worker_report", source)])
        if len(replies) == 2:
            receipt = json.loads(replies[-1])["check_receipt"]
            published.append(receipt)
            return tool_chunks([("spawn", {
                "template": "integration", "task": "Integrate", "wait": True,
                "required_check_receipt": {**source, "delivery": receipt["delivery"],
                                           "baseline": receipt["baseline"],
                                           "candidate_files": list(receipt["candidate_files"])},
            })])
        return tool_chunks([("report", {"verdict": "PASS", "summary": "handoff attempted"})])

    runtime = make_runtime(respond)
    lead = runtime.start("Hand off the checked candidate.")

    assert lead.report.verdict == "PASS" and published
    assert runtime.workers[source["worker_id"]].report.verdict == "PASS"
    if producer == "legacy":
        assert not received and "n003-integration" not in runtime.workers
        rejected, = runtime.log.query(type="spawn_rejected", worker_id=lead.id)
        assert rejected["template"] == "integration"
        assert "工作流验收声明" in rejected["detail"]
    else:
        assert runtime.workers["n003-integration"].report.verdict == "PASS"
        assert received and published[0]["baseline"] in received[0]
        assert not runtime.log.query(type="spawn_rejected")
