"""Worker templates can narrow bash without creating a second tool."""
import json
from hashlib import sha256

import pytest

from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build
from forchat.workflows.definition import WorkflowError

COMMAND = ["python", "-c", "print('scoped-command-ran')"]
OTHER = ["python", "-c", "print('unapproved')"]


def definition(path, tools, scope, *, child_tools=("bash", "report")):
    return WorkflowDef.from_dict({
        "name": "command-scope", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "Dispatch child.", "tools": ["spawn", "report"], "can_spawn": ["child"]},
            "child": {"role": "Run the configured command.", "tools": list(child_tools), "command_scope": scope},
        },
    }, path, known_tools=set(tools))


@pytest.mark.parametrize("scope", [
    None, [], ["python"], [["python", 1]], [[""]], [["py\x00thon"]],
    [{"command": COMMAND, "outputs": ["../outside"]}],
    [{"command": COMMAND, "outputs": ["result/*.bin"]}],
    [COMMAND, {"command": COMMAND, "outputs": ["result.bin"]}],
    [{"command": COMMAND, "outputs": ["result.bin"], "reuse_outputs": True}],
    [{"command": COMMAND, "outputs": [{"path": "result.bin", "sha256": "bad"}], "reuse_outputs": True}],
    [{"command": COMMAND, "outputs": ["result.bin"], "reuse_outputs": 1}],
])
def test_invalid_command_scope_is_rejected_at_load(tmp_path, scope):
    with pytest.raises(WorkflowError, match="command_scope"):
        definition(tmp_path, {"bash"}, scope)


def test_command_scope_cannot_grant_tool_access(tmp_path):
    with pytest.raises(WorkflowError, match="command_scope"):
        definition(tmp_path, {"bash"}, [COMMAND], child_tools=("report",))


def test_dispatched_worker_can_execute_only_the_serialized_command_scope(tmp_path):
    tools = build()
    workflow = definition(tmp_path, tools, [COMMAND])
    frozen = workflow.to_dict()
    workflow = WorkflowDef.from_dict(frozen, tmp_path, known_tools=set(tools))
    assert workflow.to_dict() == frozen
    report = ("report", {"verdict": "PASS", "summary": "Done"})
    provider = FakeProvider([
        tool_chunks([("spawn", {"template": "child", "task": "Execute the approved command.", "wait": True,
                                "command_scope": [OTHER]})]),
        tool_chunks([
            ("bash", {"command": OTHER}),
            ("run_shell", {"command": "python -V"}),
            ("bash", {"command": COMMAND, "cwd": "."}),
            ("bash", {"command": COMMAND, "shell": False}),
            ("bash", {"command": COMMAND}),
        ]),
        tool_chunks([report]),
        tool_chunks([report]),
    ])
    workspace = RunWorkspace.at(tmp_path / "workspace")
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=workspace, external_tools=tools)
    try:
        assert runtime.start("Execute one approved operation.").status == "done"
        spec, = [row["function"] for row in runtime._tool_specs(workflow.workers["child"])
                 if row["function"]["name"] == "bash"]
        assert spec["parameters"]["properties"]["command"]["enum"] == [COMMAND]
        assert list(spec["parameters"]["properties"]) == ["command"]
        blocked = runtime.log.query(type="tool_rejected")
        assert [row["reason"] for row in blocked] == [
            "command_scope", "not_in_whitelist", "command_scope", "command_scope"]
        assert blocked[1]["tool"] == "run_shell" and blocked[1]["tool_call_id"]
        results = [row for row in runtime.log.iter_events("tools")
                   if row["type"] == "tool_result" and row.get("tool") in {"bash", "run_shell"}]
        assert len(results) == 4 and all(row["tool"] == "bash" for row in results)
        assert all(row["passed"] is False for row in results[:-1])
        assert [row["tool_call_id"] for row in blocked if row["tool"] == "bash"] == [
            row["tool_call_id"] for row in results[:-1]]
        assert "exit=0" in results[-1]["result"] and "scoped-command-ran" in results[-1]["result"]
    finally:
        runtime.log.close()


def test_scoped_command_refusal_can_ground_a_partial_report_without_execution(tmp_path):
    tools = build()
    executions = []
    tools["bash"] = (tools["bash"][0], lambda raw: executions.append(raw) or "unexpected")
    workflow = WorkflowDef.from_dict({
        "name": "command-blocker", "entry": "owner", "workers": {"owner": {
            "role": "Verify the release.", "tools": ["bash", "report"],
            "command_scope": [COMMAND], "self_repair": True,
        }},
    }, tmp_path, known_tools=set(tools))
    refusal = "错误：命令超出模板授权。请选择 command_scope 中的命令，原样提交参数数组。"
    partial = {"verdict": "FAIL", "summary": "Package verification pending.",
               "unresolved": ["Verify the package on the authorized command path."],
               "blocker": {"reason": "Package verification command was refused.",
                           "resume_when": "The coordinator binds the command."}}
    provider = FakeProvider([
        tool_chunks([("bash", {"command": OTHER})]),
        tool_chunks([("report", {**partial, "blocker": {**partial["blocker"], "evidence_quote": refusal + "不存在"}})]),
        tool_chunks([("report", {**partial, "blocker": {**partial["blocker"], "evidence_quote": refusal}})]),
    ])
    runtime = Runtime(workflow, provider, tmp_path / "run", external_tools=tools)
    try:
        owner = runtime.start("Verify the final release.")
        refused, = [row for row in runtime.log.iter_events("tools")
                    if row["type"] == "tool_result" and row.get("tool") == "bash"]
        rejected, = runtime.log.query(type="tool_rejected", worker_id=owner.id)
        assert refused["tool_call_id"] == rejected["tool_call_id"]
        assert refused["delivery"] == rejected["delivery"] == owner.delivery
        assert refused["passed"] is False and refused["result"] == refusal
        assert not executions and not runtime.log.query(type="command_observations", worker_id=owner.id)
        assert owner.report.verdict == "FAIL" and owner.checks_passed is not True
        assert any(refusal in line for line in owner.report.evidence)
        assert len(runtime.log.query(type="report_repair_requested", worker_id=owner.id)) == 1
    finally:
        runtime.log.close()


def reuse_workflow(path, tools, argv, **overrides):
    outputs = [{"path": name, "sha256": sha256(data).hexdigest()}
               for name, data in (("left.bin", b"left"), ("right.bin", b"right"))]
    definition = WorkflowDef.from_dict({
        "name": "command-reuse", "entry": "leaf", "limits": {"shared_workspace": True},
        "workers": {"leaf": {"role": "Generate fixed files.", "tools": ["run_checks", "bash", "report"],
                             "command_scope": [{"command": argv, "outputs": outputs, "reuse_outputs": True}],
                             **overrides}},
    }, path, known_tools=set(tools))
    return WorkflowDef.from_dict(definition.to_dict(), path, known_tools=set(tools))


def test_scoped_reuse_requires_every_output_and_reports_the_actual_bytes(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "left.bin").write_bytes(b"left")
    (workspace.root / "right.bin").write_bytes(b"stale")
    script = "from pathlib import Path; Path('left.bin').write_bytes(b'left'); Path('right.bin').write_bytes(b'right')"
    argv = ["python", "-c", script]
    tools = build()
    workflow = reuse_workflow(tmp_path, tools, argv)
    command = ("bash", {"command": argv})
    provider = FakeProvider([tool_chunks([command]), tool_chunks([command]),
                             tool_chunks([("report", {"verdict": "PASS", "summary": "Two files"})])])
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=workspace, external_tools=tools)
    try:
        assert runtime.start("One stale file must be repaired.").status == "done"
        results = [row["result"] for row in runtime.log.iter_events("tools")
                   if row["type"] == "tool_result" and row.get("tool") == "bash"]
        assert len(results) == 2 and "exit=0" in results[0]
        receipt = json.loads(results[1])
        assert receipt == {"reused": True, "candidate_files": {
            "left.bin": sha256(b"left").hexdigest(), "right.bin": sha256(b"right").hexdigest(),
        }}
        assert (workspace.root / "right.bin").read_bytes() == b"right"
    finally:
        runtime.log.close()


def test_failed_output_verification_never_produces_a_reuse_receipt(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    tools = build()
    workflow = reuse_workflow(tmp_path, tools, COMMAND)
    command = ("bash", {"command": COMMAND})
    provider = FakeProvider([tool_chunks([command]), tool_chunks([command]),
                             tool_chunks([("report", {"verdict": "FAIL", "summary": "No output"})])])
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=workspace, external_tools=tools)
    try:
        runtime.start("Verify the actual outputs.")
        assert len(runtime.log.query(type="command_outputs_mismatch")) == 2
        assert not runtime.log.query(type="command_outputs_reused")
    finally:
        runtime.log.close()


def test_reusing_verified_outputs_preserves_current_check_receipt(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "left.bin").write_bytes(b"left")
    (workspace.root / "right.bin").write_bytes(b"right")
    (workspace.root / "verify.py").write_text("print('checked')\n", encoding="utf-8")
    scope = {"checks": [{"script": "verify.py"}], "candidate_files": ["left.bin", "right.bin"]}
    tools = build()
    workflow = reuse_workflow(tmp_path, tools, COMMAND, require_checks=True, check_scope=scope)
    provider = FakeProvider([
        tool_chunks([("run_checks", scope)]),
        tool_chunks([("bash", {"command": COMMAND})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "Checked", "include_check_receipt": True})]),
    ])
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=workspace, external_tools=tools)
    try:
        report = runtime.start("Reuse already checked outputs.").report
        assert report.verdict == "PASS" and report.check_receipt["candidate_files"]
        assert len(runtime.log.query(type="command_outputs_reused")) == 1
    finally:
        runtime.log.close()


def test_matching_outputs_still_require_current_command_permission(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "left.bin").write_bytes(b"left")
    (workspace.root / "right.bin").write_bytes(b"right")
    tools = build()
    workflow = reuse_workflow(tmp_path, tools, COMMAND)
    provider = FakeProvider([
        tool_chunks([("bash", {"command": COMMAND})]),
        tool_chunks([("report", {"verdict": "FAIL", "summary": "Permission changed"})]),
    ])

    def guard(name, raw, scope):
        if name == "bash" and json.loads(raw).get("path") == "right.bin":
            return "此输出的授权已撤回"
        return None

    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=workspace,
                      external_tools=tools, guard=guard)
    try:
        runtime.start("Check current permission before reuse.")
        denied, = runtime.log.query(type="tool_denied")
        assert denied["path"] == "right.bin"
        assert not runtime.log.query(type="command_outputs_reused")
    finally:
        runtime.log.close()
