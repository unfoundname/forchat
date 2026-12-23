"""Correct report references once, while preserving the delivered files."""
import json
from hashlib import sha256
from threading import RLock
from types import SimpleNamespace

import pytest

from forchat.policy import Policy
from forchat.primitives import EventLog, Runtime, RunWorkspace, WorkerTemplate, WorkflowDef
from forchat.primitives.check_receipt import published_check_receipt_view
from forchat.primitives.types import WorkerInstance
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build
from forchat.workflows.report_guard import ReportMixin, report_outputs_problem
from forchat.workflows.review_handoff import handoff_proof
from forchat.worktree import GitWorktreeFactory, git_at


def run_case(tmp_path, steps, *, existing=True, check_scope=None, require_changes=False, followup=False):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "request.txt").write_text("input", encoding="utf-8")
    (workspace.root / "check.py").write_text("print('verified')\n", encoding="utf-8")
    if existing:
        (workspace.root / "delivery.txt").write_text("correct", encoding="utf-8")
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "report-output-handoff", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "dispatch", "can_spawn": ["leaf"],
                     "tools": ["spawn", "report", "send_worker", "wait_workers"]},
            "leaf": {"role": "deliver", "tools": ["write_file", "report", "run_checks"], **(
                {"require_checks": True, "check_scope": check_scope} if check_scope else {}
            )},
        },
    }, tmp_path, known_tools=set(tools))
    dispatch = {"template": "leaf", "task": "deliver", "wait": True,
                "required_inputs": ["request.txt"], "required_outputs": ["delivery.txt"],
                "report_required_outputs": True}
    if require_changes:
        dispatch["require_output_changes"] = True
    root_steps = [[("spawn", dispatch)]]
    if followup:
        root_steps += [
            [("send_worker", {"worker_id": "n002-leaf", "message": "repair the delivery"})],
            [("wait_workers", {"worker_ids": ["n002-leaf"]})],
        ]
    root_steps.append([("report", {"verdict": "PASS", "summary": "finished"})])
    provider = FakeProvider(TemplateResponder({
        "root": [tool_chunks(calls) for calls in root_steps],
        "leaf": [tool_chunks(calls) for calls in steps],
    }))
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=workspace,
                      external_tools=tools, guard=Policy(workspace.root).check)
    runtime.start("Check report scope.")
    return runtime, workspace.root


def report(paths, verdict="PASS"):
    return ("report", {"verdict": verdict, "summary": "delivered", "artifacts": paths})


def test_report_uses_verified_dispatch_outputs_when_list_omitted(tmp_path):
    runtime, _ = run_case(tmp_path, [[("report", {"verdict": "PASS", "summary": "delivered"})]])
    try:
        leaf = runtime.workers["n002-leaf"]
        assert leaf.report.verdict == "PASS" and leaf.report.artifacts == ["delivery.txt"]
        assert not runtime.log.query(type="report_rejected", worker_id=leaf.id)
    finally:
        runtime.log.close()


@pytest.mark.parametrize("changed_input", [False, True])
def test_host_worker_replacement_keeps_the_original_delivery_contract(tmp_path, changed_input):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    original_input = b"original request"
    (workspace.root / "request.txt").write_bytes(original_input)
    (workspace.root / "check.py").write_text(
        "from pathlib import Path\n"
        "assert Path('delivery.txt').read_text(encoding='utf-8') in ('original', 'replacement')\n", encoding="utf-8",
    )
    (workspace.root / "other.py").write_text("print('unrelated')\n", encoding="utf-8")
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "replace-delivery", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "coordinate", "can_spawn": ["leaf"], "tools": ["spawn", "wait_workers", "report"]},
            "leaf": {"role": "deliver", "require_checks": True, "tools": ["write_file", "run_checks", "report"]},
        },
    }, tmp_path, known_tools=set(tools))
    scope = {"checks": [{"script": "check.py"}], "candidate_files": ["delivery.txt"]}
    spawn = tool_chunks([("spawn", {
        "template": "leaf", "task": "Deliver the original scope", "wait": True, "fork_context": True,
        "paths": ["delivery.txt", "check.py", "other.py"], "check_scope": scope,
        "required_inputs": [{"path": "request.txt", "sha256": sha256(original_input).hexdigest()}],
        "required_outputs": ["delivery.txt"], "report_required_outputs": True, "require_output_changes": True,
    })])
    inherited = "Preserve my exact instruction in this fork."
    spawn[0]["choices"][0]["delta"]["content"] = inherited
    first_report = report(["delivery.txt"])
    wrong_check = ("run_checks", {"checks": [{"script": "other.py"}]})
    replies = iter([
        tool_chunks([("write_file", {"path": "delivery.txt", "content": "original"}), ("run_checks", {}), first_report]),
        tool_chunks([wrong_check, first_report]),
        tool_chunks([("run_checks", {}), first_report]),
        tool_chunks([("write_file", {"path": "delivery.txt", "content": "replacement"}), ("run_checks", {}), first_report]),
    ])
    root_round = 0
    replacement_messages = []

    def respond(messages):
        nonlocal root_round
        if "模板 leaf，" in messages[0]["content"]:
            if "n003-leaf" in messages[0]["content"]:
                replacement_messages.extend(messages)
            return next(replies)
        root_round += 1
        if root_round == 1:
            return spawn
        if root_round == 2:
            if changed_input:
                (workspace.root / "request.txt").write_bytes(b"different request")
            child = runtime.replace_worker("n002-leaf", "Review and repair the delivery")
            assert child is not None
            return tool_chunks([("wait_workers", {"worker_ids": [child.id]})])
        return tool_chunks([report([], "FAIL" if changed_input else "PASS")])

    runtime = Runtime(workflow, FakeProvider(respond), tmp_path / "run", workspace=workspace,
                      external_tools=tools, guard=Policy(workspace.root).check)
    try:
        runtime.start("Repair a delivery with the existing check gates")
        original, replacement = (runtime.workers[wid] for wid in ("n002-leaf", "n003-leaf"))
        assert original.status == "done" and replacement.scope == original.scope
        if changed_input:
            assert replacement.status == "failed" and not replacement_messages
            terminal, = runtime.log.query(type="worker_done", worker_id=replacement.id)
            assert terminal["reason"] == "input_handoff_invalidated"
        else:
            rejects = runtime.log.query(type="report_rejected", worker_id=replacement.id)
            assert [event["reason"] for event in rejects] == ["checks", "artifact_unavailable"]
            assert "没有新变化" in rejects[1]["error"]
            assert replacement.status == "done" and replacement.check_scope == scope
            assert any(message.get("content") == inherited for message in replacement_messages)
            assert (workspace.root / "delivery.txt").read_text(encoding="utf-8") == "replacement"
    finally:
        runtime.log.close()


def test_missing_file_can_be_implemented_after_report_rejection(tmp_path):
    runtime, workspace = run_case(tmp_path, [
        [report(["delivery.txt"])],
        [("write_file", {"path": "delivery.txt", "content": "ready"}), report(["delivery.txt"])],
    ], existing=False)
    try:
        leaf = runtime.workers["n002-leaf"]
        assert leaf.status == "done" and (workspace / "delivery.txt").read_text(encoding="utf-8") == "ready"
        assert runtime.log.query(type="report_rejected", worker_id=leaf.id)[0]["reason"] == "artifact_unavailable"
        assert not runtime.log.query(type="report_correction_round", worker_id=leaf.id)
    finally:
        runtime.log.close()


@pytest.mark.parametrize("existing", [True, False])
def test_required_output_changes_can_be_made_after_rejection(tmp_path, existing):
    unchanged = [("write_file", {"path": "delivery.txt", "content": "correct"})] if existing else []
    runtime, workspace = run_case(tmp_path, [
        [*unchanged, report(["delivery.txt"])],
        [("write_file", {"path": "delivery.txt", "content": "ready"}), report(["delivery.txt"])],
    ], existing=existing, require_changes=True)
    try:
        leaf = runtime.workers["n002-leaf"]
        assert leaf.status == "done" and (workspace / "delivery.txt").read_text(encoding="utf-8") == "ready"
        rejects = runtime.log.query(type="report_rejected", worker_id=leaf.id)
        assert len(rejects) == 1
        if existing:
            assert "没有新变化" in rejects[0]["error"]
        for event in ("worker_created", "report"):
            assert runtime.log.query(type=event, worker_id=leaf.id)[0]["required_outputs"] == ["delivery.txt"]
    finally:
        runtime.log.close()


def test_followup_output_changes_use_the_previous_delivery_as_baseline(tmp_path):
    runtime, workspace = run_case(tmp_path, [
        [("write_file", {"path": "delivery.txt", "content": "first"}), report(["delivery.txt"])],
        [report(["delivery.txt"])],
        [("write_file", {"path": "delivery.txt", "content": "corrected"}), report(["delivery.txt"])],
    ], require_changes=True, followup=True)
    try:
        leaf = runtime.workers["n002-leaf"]
        assert leaf.delivery == 2 and leaf.status == "done"
        assert (workspace / "delivery.txt").read_text(encoding="utf-8") == "corrected"
        rejected, = runtime.log.query(type="report_rejected", worker_id=leaf.id)
        assert "没有新变化" in rejected["error"]
        started, = runtime.log.query(type="worker_followup_started", worker_id=leaf.id)
        assert started["required_outputs"] == ["delivery.txt"]
        reports = runtime.log.query(type="report", worker_id=leaf.id)
        assert [item["delivery"] for item in reports] == [1, 2]
        assert all(item["required_outputs"] == ["delivery.txt"] for item in reports)
    finally:
        runtime.log.close()


def test_followup_keeps_the_declared_report_paths_in_the_current_prompt(tmp_path):
    runtime, _ = run_case(tmp_path, [
        [report(["delivery.txt"])],
        [report(["delivery.txt"])],
    ], followup=True)
    try:
        leaf = runtime.workers["n002-leaf"]
        assert leaf.delivery == 2 and leaf.status == "done"
        current_prompt = runtime._initial_messages(leaf, runtime.wf.workers["leaf"])[0]["content"]
        assert '"outputs":{"delivery.txt":"present"}' in current_prompt
        assert '"inputs"' not in current_prompt
        assert "每项只填路径" in current_prompt
    finally:
        runtime.log.close()


def test_output_baseline_survives_recovery_from_the_start_event(tmp_path):
    runtime, workspace = run_case(tmp_path, [
        [("write_file", {"path": "delivery.txt", "content": "first"}), report(["delivery.txt"])],
    ], require_changes=True)
    leaf = runtime.workers["n002-leaf"]
    baseline = leaf.dispatch_preflight["output_baseline"]
    runtime.log.close()
    runtime._worker_state_path(leaf.id).unlink()

    restored = Runtime(runtime.wf, runtime.provider, runtime.dir, workspace=runtime.workspace,
                       external_tools=runtime.external, guard=Policy(workspace).check)
    try:
        leaf = restored.workers[leaf.id]
        assert leaf.dispatch_preflight["output_baseline"] == baseline
        assert leaf.dispatch_preflight["output_baseline_delivery"] == 1
    finally:
        restored.log.close()


def test_correction_in_the_same_response_cannot_reopen_writes(tmp_path):
    runtime, workspace = run_case(tmp_path, [[
        report(["delivery.txt", "request.txt"]), report(["delivery.txt"]),
        ("write_file", {"path": "delivery.txt", "content": "unexpected"}),
    ]])
    try:
        assert runtime.workers["n002-leaf"].report.artifacts == ["delivery.txt"]
        assert (workspace / "delivery.txt").read_text(encoding="utf-8") == "correct"
    finally:
        runtime.log.close()


@pytest.mark.parametrize(("verdict", "signed"), [("PASS", False), ("FAIL", True)])
def test_accepted_report_closes_the_current_delivery(tmp_path, verdict, signed):
    scope = {"checks": [{"script": "check.py"}], "candidate_files": ["delivery.txt"]} if signed else None
    first = ("report", {"verdict": verdict, "summary": "Established result", "artifacts": ["delivery.txt"],
                        "include_check_receipt": signed})
    calls = [("run_checks", {})] if signed else []
    calls.extend([
        first,
        ("write_file", {"path": "delivery.txt", "content": "late overwrite"}),
        ("report", {"verdict": "FAIL", "summary": "Late report", "artifacts": ["delivery.txt"]}),
    ])
    runtime, workspace = run_case(tmp_path, [calls], check_scope=scope)
    try:
        leaf = runtime.workers["n002-leaf"]
        assert (workspace / "delivery.txt").read_text(encoding="utf-8") == "correct"
        assert leaf.report.summary == "Established result" and leaf.report.verdict == verdict
        assert leaf.status == ("done" if verdict == "PASS" else "failed")
        assert bool(published_check_receipt_view(leaf)) is signed
        assert not runtime.log.query(type="report_rejected", worker_id=leaf.id)
    finally:
        runtime.log.close()


def test_unchecked_candidate_can_run_checks_before_reference_correction(tmp_path):
    scope = {"checks": [{"script": "check.py"}], "candidate_files": ["delivery.txt"]}
    runtime, _ = run_case(tmp_path, [
        [report(["delivery.txt", "request.txt"])],
        [("run_checks", scope), report(["delivery.txt", "request.txt"])],
        [report(["delivery.txt"])],
    ], check_scope=scope)
    try:
        leaf = runtime.workers["n002-leaf"]
        assert leaf.status == "done"
        assert [row["reason"] for row in runtime.log.query(type="report_rejected", worker_id=leaf.id)] == [
            "checks", "artifact_reference",
        ]
        assert len(runtime.log.query(type="report_correction_round", worker_id=leaf.id)) == 1
    finally:
        runtime.log.close()


@pytest.mark.parametrize("change_after_draft", [False, True])
def test_artifact_only_correction_preserves_report_and_rechecks_receipt(tmp_path, monkeypatch, change_after_draft):
    scope = {"checks": [{"script": "check.py"}], "candidate_files": ["delivery.txt"]}
    execute = Runtime._execute_tool

    def on_tool_call(runtime, worker, tpl, call, messages):
        if worker.id == "n002-leaf" and call["name"] == "report" and set(json.loads(call["arguments"])) == {"artifacts"}:
            spec, = [spec["function"] for spec in runtime._tool_specs(tpl, worker)
                     if spec["function"]["name"] == "report"]
            assert spec["parameters"]["oneOf"][0] == {"required": ["artifacts"], "maxProperties": 1}
            if change_after_draft:
                (runtime.workspace.root / "delivery.txt").write_text("new candidate", encoding="utf-8")
        return execute(runtime, worker, tpl, call, messages)

    monkeypatch.setattr(Runtime, "_execute_tool", on_tool_call)
    runtime, _ = run_case(tmp_path, [
        [("run_checks", {}), ("report", {
            "verdict": "PASS", "summary": "Verified the original delivery.", "evidence": ["check.py passed"],
            "artifacts": ["request.txt"], "include_check_receipt": True,
        })],
        [("report", {"artifacts": ["delivery.txt"]})],
    ], check_scope=scope)
    try:
        leaf = runtime.workers["n002-leaf"]
        assert leaf.report.summary == "Verified the original delivery."
        assert leaf.report.evidence == ["check.py passed"]
        assert leaf.report.artifacts == ["delivery.txt"]
        reasons = [row["reason"] for row in runtime.log.query(type="report_rejected", worker_id=leaf.id)]
        if change_after_draft:
            assert leaf.report.verdict == "FAIL" and leaf.report.check_receipt is None
            assert reasons == ["artifact_reference", "checks"]
        else:
            assert leaf.report.verdict == "PASS"
            assert set(leaf.report.check_receipt["candidate_files"]) == {"delivery.txt"}
            assert reasons == ["artifact_reference"]
        spec, = [spec["function"] for spec in runtime._tool_specs(runtime.wf.workers["leaf"])
                 if spec["function"]["name"] == "report"]
        assert spec["parameters"]["required"] == ["summary", "verdict"]
    finally:
        runtime.log.close()


@pytest.mark.parametrize("correction", [
    {"artifacts": [42]},
    {"artifacts": ["delivery.txt"], "unrecognized": True},
])
def test_artifact_only_correction_rejects_invalid_fields(tmp_path, correction):
    runtime, _ = run_case(tmp_path, [
        [report(["request.txt"])],
        [("report", correction)],
    ])
    try:
        leaf = runtime.workers["n002-leaf"]
        assert leaf.report.verdict == "FAIL"
        assert [row["reason"] for row in runtime.log.query(type="report_rejected", worker_id=leaf.id)] == [
            "artifact_reference", "invalid_report",
        ]
    finally:
        runtime.log.close()


def test_artifact_only_correction_requires_a_draft_in_this_delivery(tmp_path):
    correction = ("report", {"artifacts": ["delivery.txt"]})
    runtime, _ = run_case(tmp_path, [
        [report(["request.txt"])], [report(["request.txt"])],
        [correction], [report(["delivery.txt"], "FAIL")],
    ], followup=True)
    try:
        leaf = runtime.workers["n002-leaf"]
        assert leaf.delivery == 2 and leaf.report.verdict == "FAIL"
        assert [row["reason"] for row in runtime.log.query(type="report_rejected", worker_id=leaf.id)] == [
            "artifact_reference", "artifact_reference", "invalid_report",
        ]
    finally:
        runtime.log.close()


def test_old_contract_draft_restores_in_the_shared_report_state():
    worker = WorkerInstance(id="n001-leaf", template="leaf", task="deliver")
    draft = {"report": {"verdict": "PASS", "summary": "saved"}, "problem": "old contract reference"}
    worker.restore_execution_state({"contract_report_draft": draft})
    assert worker.report_draft == draft
    assert worker.execution_state()["report_draft"] == draft


@pytest.fixture
def slice_report(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    root = workspace.root
    source = "src/page.tsx"
    (root / "src").mkdir()
    (root / source).write_text("base", encoding="utf-8")
    for args in (["init", "-q"], ["add", "--", source],
                 ["-c", "user.name=QA", "-c", "user.email=qa@example.invalid", "commit", "-qm", "base"]):
        result = git_at(root, *args, timeout=30)
        assert result.returncode == 0, result.stderr
    factory = GitWorktreeFactory(root, root / ".worktrees")
    tree = ".worktrees/owner"
    factory.ensure_slice(root / tree, root)
    output = f"{tree}/{source}"
    (root / output).write_text("candidate", encoding="utf-8")
    runtime = SimpleNamespace(workspace=workspace, worktree_factory=factory, guard=Policy(root).check)
    worker = WorkerInstance(id="n002-leaf", template="leaf", task="deliver", scope=[tree])
    worker.workspace_path = str(root)
    worker.dispatch_preflight = {"workspace": str(root), "slice_checkout": tree,
                                 "report_required_outputs": True, "outputs": [output]}
    worker.artifacts = ["artifacts/report.md"]
    return runtime, worker, source, output


def test_slice_report_canonicalizes_only_the_declared_owner_file(slice_report):
    runtime, worker, local, output = slice_report
    args = report([local, output, worker.artifacts[0]])[1]
    result, problem, _ = report_outputs_problem(runtime, worker, args)
    assert not problem
    assert result["artifacts"] == [output, worker.artifacts[0]]
    assert args["artifacts"] == [local, output, worker.artifacts[0]]


@pytest.mark.parametrize("fault", [
    "sibling", "nested_tree", "escape", "unknown", "scope", "unregistered", "link", "ambiguous_declarations",
])
def test_slice_report_rejects_unowned_or_nonordinary_alias(slice_report, fault):
    runtime, worker, local, output = slice_report
    root = runtime.workspace.root
    if fault == "scope":
        worker.scope = [".worktrees/sibling"]
    elif fault == "unregistered":
        (root / worker.scope[0] / ".git").unlink()
    elif fault == "link":
        (root / output).unlink()
        (root / output).hardlink_to(root / local)
    elif fault == "ambiguous_declarations":
        worker.dispatch_preflight["outputs"].append(f"{worker.scope[0]}/./{local}")
    elif fault == "sibling":
        runtime.worktree_factory.ensure_slice(root / ".worktrees/sibling", root)
        local = f".worktrees/sibling/{local}"
    else:
        local = {"nested_tree": f"inner/.worktrees/leaf/{local}", "escape": f"../{local}",
                 "unknown": "src/other.tsx"}[fault]
    _, problem, _ = report_outputs_problem(runtime, worker, report([local], "FAIL")[1])
    assert "未声明的工作区产物" in problem


def test_slice_report_alias_cannot_reuse_stale_output_baseline(slice_report):
    runtime, worker, local, output = slice_report
    worker.dispatch_preflight.update(require_output_changes=True, output_baseline_delivery=2, output_baseline={output: None})
    _, problem, _ = report_outputs_problem(runtime, worker, report([local])[1])
    assert "无法核对本轮必需产物" in problem


def test_report_checks_advertised_commit_and_accepts_committed_slice_additions(slice_report, tmp_path):
    runtime, worker, local, output = slice_report
    runtime.workers = {}
    factory = runtime.worktree_factory
    tree = runtime.workspace.root / worker.scope[0]
    base = factory.revision(runtime.workspace.root)
    worker.dispatch_preflight["slice_base"] = base
    extra = "src/SearchResultGroup.tsx"
    (tree / extra).write_text("export const group = []", encoding="utf-8")
    for args in (["add", "--", local, extra],
                 ["-c", "user.name=QA", "-c", "user.email=qa@example.invalid", "commit", "-qm", "candidate"]):
        result = git_at(tree, *args, timeout=30)
        assert result.returncode == 0, result.stderr
    head = factory.revision(tree)
    args = {**report([local, extra])[1], "source_commit": head[:7]}
    assert handoff_proof(runtime, worker, args) == (head, "")
    assert "不匹配" in handoff_proof(runtime, worker, {**args, "source_commit": base})[1]
    normalized, problem, _ = report_outputs_problem(runtime, worker, args)
    assert not problem and normalized["artifacts"] == [output, f"{worker.scope[0]}/{extra}"]
    reporter = ReportMixin()
    reporter.__dict__.update(runtime.__dict__, _lock=RLock(), log=EventLog(tmp_path / "report-log"))
    reporter._run_hooks = lambda *args: None
    worker.parent_id = "n001-root"
    template = WorkerTemplate("leaf", role="Deliver")
    partial = {**args, "verdict": "FAIL"}
    try:
        assert "不匹配" in reporter._tool_report(worker, template, {**partial, "source_commit": base})
        assert reporter._tool_report(worker, template, partial) == "report 已记录"
        assert not worker.report.source_commit and worker.report.slice_revision["head"] == head
    finally:
        reporter.log.close()
    (tree / extra).write_text("uncommitted", encoding="utf-8")
    assert "未声明" in report_outputs_problem(runtime, worker, args)[1]
