"""Declared outputs use the scope the worker will actually receive."""
from __future__ import annotations

import json

import pytest

from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build


def check_batch_output_scope(base):
    workspace = RunWorkspace.at(base / "workspace")
    (workspace.root / "spec.txt").write_text("ready", encoding="utf-8")
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "output-scope", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "dispatch", "tools": ["spawn_batch", "report"], "can_spawn": ["leaf"]},
            "leaf": {"role": "work", "tools": ["write_file", "report"]},
        },
    }, base_dir=base, known_tools=set(tools))
    children = [
        {"template": "leaf", "task": "wrong scope", "paths": ["spec.txt"],
         "required_inputs": ["spec.txt"], "required_outputs": ["core.txt"]},
        {"template": "leaf", "task": "ready scope", "paths": ["core.txt"],
         "required_inputs": ["spec.txt"], "required_outputs": ["core.txt"]},
    ]
    provider = FakeProvider(TemplateResponder({
        "root": [tool_chunks([("spawn_batch", {"wait": True, "children": children})]),
                 tool_chunks([("report", {"verdict": "FAIL", "summary": "batch finished"})])],
        "leaf": [tool_chunks([("write_file", {"path": "core.txt", "content": "accepted"}),
                              ("report", {"verdict": "PASS", "summary": "wrote core"})]) for _ in children],
    }))
    runtime = Runtime(workflow, provider, base / "run", workspace=workspace, external_tools=tools,
                      guard=Policy(workspace.root).check)
    runtime.start("do not start a worker that cannot write the declared output")
    assert [(w.task, w.status) for w in runtime.workers.values() if w.template == "leaf"] == [("ready scope", "done")]
    rejected = runtime.log.query(type="spawn_rejected")[0]
    assert rejected["reason"] == "output_not_writable" and rejected["path"] == "core.txt"
    assert (workspace.root / "core.txt").read_text(encoding="utf-8") == "accepted"


@pytest.mark.parametrize("bad_paths", [["owned/broken\x00.txt"], False])
def test_invalid_scope_grant_rejects_only_its_batch_item(tmp_path, bad_paths):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    workflow = WorkflowDef.from_dict({
        "name": "scope-grant-batch",
        "entry": "root",
        "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "dispatch", "tools": ["spawn_batch", "report"],
                     "scope": ["owned"], "can_spawn": ["leaf"]},
            "leaf": {"role": "complete the assigned branch", "tools": ["report"]},
        },
    }, tmp_path)
    children = [
        {"template": "leaf", "task": "invalid", "paths": bad_paths},
        {"template": "leaf", "task": "valid", "paths": ["owned/ready.txt"]},
    ]
    report = tool_chunks([("report", {"verdict": "PASS", "summary": "finished"})])
    provider = FakeProvider(TemplateResponder({
        "root": [tool_chunks([("spawn_batch", {"children": children, "wait": True})]), report],
        "leaf": [report, report],
    }))
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=workspace)
    try:
        root = runtime.start("Reject the broken child grant and continue the batch.")
        leaf, = (worker for worker in runtime.workers.values() if worker.template == "leaf")
        assert leaf.task == "valid" and leaf.scope == ["owned/ready.txt"]
        assert leaf.status == "done"
        rejected, = runtime.log.query(type="spawn_rejected", worker_id=root.id)
        assert rejected["reason"] == "scope_grant"
        assert not runtime.log.query(type="tool_error", worker_id=root.id)
    finally:
        runtime.log.close()


@pytest.mark.parametrize("via_hook", [False, True])
def test_child_template_scope_stays_within_parent_authority(tmp_path, via_hook):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    branch_names = ["outside", "inside"]
    root_spec = {"role": "dispatch", "tools": ["spawn_batch", "report"], "scope": ["owned"],
                 "can_spawn": branch_names}
    if via_hook:
        root_spec["hooks"] = {"on_start": [{"spawn": branch, "wait": True} for branch in branch_names]}
    workflow = WorkflowDef.from_dict({
        "name": "implicit-scope-grant",
        "entry": "root",
        "limits": {"shared_workspace": True},
        "workers": {
            "root": root_spec,
            "outside": {"role": "work", "scope": ["outside"], "tools": ["report"]},
            "inside": {"role": "work", "scope": ["owned/branch"], "tools": ["report"]},
        },
    }, tmp_path)
    report = tool_chunks([("report", {"verdict": "PASS", "summary": "finished"})])
    children = [{"template": branch, "task": branch} for branch in branch_names]
    batch = tool_chunks([("spawn_batch", {"children": children, "wait": True})])
    provider = FakeProvider(TemplateResponder({
        "root": [report] if via_hook else [batch, report],
        "outside": [report],
        "inside": [report],
    }))
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=workspace)
    try:
        root = runtime.start("Only start branches inside the current grant.")
        child, = (worker for worker in runtime.workers.values() if worker.parent_id == root.id)
        assert child.template == "inside" and child.scope == ["owned/branch"] and child.status == "done"
        rejected, = runtime.log.query(type="spawn_rejected", worker_id=root.id)
        assert rejected["reason"] == "scope_grant" and rejected["template"] == "outside"
    finally:
        runtime.log.close()


def _binary_batch(base, *, change_after_dispatch=False):
    workspace = RunWorkspace.at(base / "workspace")
    tools = build()
    ready = "ready.bin"
    denied = "denied.bin"
    ready_command = ["python", "-c", "from pathlib import Path; Path('ready.bin').write_bytes(bytes([0, 255]))"]
    blocked_command = ["python", "-c", "from pathlib import Path; Path('blocked.bin').write_bytes(bytes([15]))"]
    workflow = WorkflowDef.from_dict({
        "name": "binary-output-scope", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "dispatch", "tools": ["spawn_batch", "report"], "can_spawn": ["ready", "denied"]},
            "ready": {"role": "write", "tools": ["bash", "report"],
                      "command_scope": [{"command": ready_command, "outputs": [ready]}]},
            "denied": {"role": "write", "tools": ["bash", "report"],
                       "command_scope": [{"command": blocked_command, "outputs": ["blocked.bin", denied]}]},
        },
    }, base, known_tools=set(tools))
    workflow = WorkflowDef.from_dict(workflow.to_dict(), base, known_tools=set(tools))
    children = [{"template": "denied", "task": "blocked output", "required_outputs": ["blocked.bin"]},
                {"template": "ready", "task": "ready output", "required_outputs": [ready]}]
    provider = TemplateResponder({
        "root": [tool_chunks([("spawn_batch", {"wait": True, "children": children})]),
                 tool_chunks([("report", {"verdict": "FAIL", "summary": "batch finished"})])],
        "ready": [tool_chunks([("bash", {"command": ready_command}),
                               ("report", {"verdict": "FAIL" if change_after_dispatch else "PASS",
                                           "summary": "done"})])],
    })

    def respond(messages):
        if change_after_dispatch and "模板 ready，" in messages[0]["content"]:
            (workspace.root / ready).mkdir()
        return provider(messages)

    policy = Policy(workspace.root)

    def guard(name, raw, scope):
        args = json.loads(raw)
        if name == "bash" and args.get("path") == denied:
            return "binary output denied"
        return policy.check(name, raw, scope)

    runtime = Runtime(workflow, FakeProvider(respond), base / "run", workspace=workspace,
                      external_tools=tools, guard=guard)
    runtime.start("Check the command's complete output set.")
    return runtime, workspace.root


def test_scoped_binary_batch_rejects_an_unwritable_companion_path(tmp_path):
    runtime, workspace = _binary_batch(tmp_path)
    assert [worker.template for worker in runtime.workers.values()] == ["root", "ready"]
    rejected, = runtime.log.query(type="spawn_rejected")
    assert rejected["path"] == "denied.bin" and rejected["detail"] == "binary output denied"
    assert (workspace / "ready.bin").read_bytes() == bytes([0, 255])
    assert not (workspace / "blocked.bin").exists()


def test_scoped_binary_command_rechecks_output_before_writing(tmp_path):
    runtime, workspace = _binary_batch(tmp_path, change_after_dispatch=True)
    denied, = runtime.log.query(type="tool_denied")
    assert denied["tool"] == "bash" and denied["path"] == "ready.bin"
    assert (workspace / "ready.bin").is_dir()


def test_attachment_only_worker_gets_actionable_output_rejection(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    workflow = WorkflowDef.from_dict({
        "name": "review-artifact",
        "entry": "root",
        "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "Coordinate", "tools": ["spawn", "report"], "can_spawn": ["review"]},
            "review": {"role": "Review", "tools": ["write_artifact", "report"]},
        },
    }, tmp_path)
    spawn = {"template": "review", "task": "Review the candidate and attach findings.", "wait": True}
    required = {"required_outputs": ["notes/review.md"], "report_required_outputs": True}
    provider = FakeProvider(TemplateResponder({
        "root": [
            tool_chunks([("spawn", {**spawn, **required})]),
            tool_chunks([("spawn", spawn)]),
            tool_chunks([("report", {"verdict": "PASS", "summary": "Reviewed."})]),
        ],
        "review": [
            tool_chunks([("write_artifact", {"name": "review.md", "content": "Findings."})]),
            tool_chunks([("report", {"verdict": "PASS", "summary": "Review attached."})]),
        ],
    }))
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=workspace)
    assert runtime.start("Obtain a review attachment.").status == "done"
    rejected, = runtime.log.query(type="spawn_rejected")
    assert rejected["reason"] == "output_not_writable"
    assert rejected["path"] == "notes/review.md"
    assert "write_artifact" in rejected["detail"]
    assert "移除 report_required_outputs" in rejected["detail"]
    reviews = [worker for worker in runtime.workers.values() if worker.template == "review"]
    assert len(reviews) == 1 and reviews[0].status == "done"
    artifact, = reviews[0].report.artifacts
    assert (runtime.dir / artifact).read_text(encoding="utf-8") == "Findings."
    assert not (workspace.root / "notes/review.md").exists()


def test_batch_executor_refusal_is_local_to_one_child(tmp_path, monkeypatch):
    workflow = WorkflowDef.from_dict({
        "name": "batch-executor-refusal", "entry": "root",
        "workers": {
            "root": {"role": "coordinate", "can_spawn": ["leaf"], "tools": ["spawn_batch", "report"]},
            "leaf": {"role": "deliver", "tools": ["report"]},
        },
    }, tmp_path)
    children = [{"template": "leaf", "task": name} for name in ("rejected", "ready one", "ready two")]
    provider = FakeProvider(TemplateResponder({
        "root": [tool_chunks([("spawn_batch", {"wait": True, "children": children})]),
                 tool_chunks([("report", {"verdict": "FAIL", "summary": "One dispatch refused"})])],
        "leaf": [tool_chunks([("report", {"verdict": "PASS", "summary": "Delivered"})])] * 2,
    }))
    runtime = Runtime(workflow, provider, tmp_path / "run")
    submit = runtime.scheduler._pool.submit
    refused = []

    def refuse_first(fn, *args, **kwargs):
        if not refused:
            refused.append((fn, args, kwargs))
            raise RuntimeError("executor could not start this thread")
        return submit(fn, *args, **kwargs)

    monkeypatch.setattr(runtime.scheduler._pool, "submit", refuse_first)
    try:
        root = runtime.start("Deliver three independent slices")
        rejected = runtime.workers["n002-leaf"]
        assert root.report.verdict == "FAIL" and rejected.status == "failed"
        assert rejected.report and "executor could not start" in rejected.report.summary
        assert [runtime.workers[f"n00{i}-leaf"].status for i in (3, 4)] == ["done", "done"]
        assert runtime.scheduler.stats()["submitted"] == 2 and runtime.scheduler.stats()["pending"] == 0
        finish, = runtime.log.query(type="worker_done", worker_id=rejected.id)
        assert finish["reason"] == "submission_failed"
        batch, = (event for event in runtime.log.iter_events("tools")
                  if event["type"] == "tool_result" and event.get("tool") == "spawn_batch")
        assert all(text in batch["result"] for text in ("第 1 项", rejected.id, "n003-leaf", "n004-leaf"))

        # An executor can retain its callable if thread creation fails after enqueue.
        fn, args, kwargs = refused[0]
        fn(*args, **kwargs)
        assert not runtime.log.query(type="worker_started", worker_id=rejected.id)
    finally:
        runtime.log.close()
