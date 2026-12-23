"""Two projects share a workflow while publication follows each project's receipt."""
import io
import json
import re
import shutil
import time
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from forchat.check_evidence import file_fingerprints
from forchat.desktop_workspace import workspace_snapshot
from forchat.dot_dispatch import DotDispatch
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.project_preview import ProjectPreviews
from forchat.project_preview_http import versions_get
from forchat.project_tasks import ProjectTasks
from forchat.providers import FakeProvider, tool_chunks
from forchat.run_batch import RunBatch, _run_view, tree_sha256
from forchat.run_batch_proof import publication_proof
from forchat.server_manager import RunManager
from forchat.session_http import _workflow_available
from forchat.session_store import SessionStore
from forchat.tool_bridge import build
from forchat.workflow_registry import WorkflowRegistry


PACKAGE = Path(__file__).resolve().parents[1] / "examples" / "workflows" / "project-delivery"


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _seed(root, project):
    root.mkdir()
    (root / "spec.txt").write_text("settled gradually", encoding="utf-8")
    (root / "check.py").write_text(
        "from pathlib import Path\n"
        "assert Path('motion.txt').read_bytes() == Path('spec.txt').read_bytes(), 'jumped to the end'\n",
        encoding="utf-8",
    )
    pins = [{"path": path, "sha256": digest}
            for path, digest in file_fingerprints(root, ["spec.txt", "check.py"]).items()]
    dispatch = [{"template": "implementation", "task": project, "paths": ["motion.txt"],
                 "required_outputs": ["motion.txt"], "report_required_outputs": True,
                 "require_output_changes": True}]
    _write_json(root / "dispatch.json", dispatch)
    dispatch_digest = file_fingerprints(root, ["dispatch.json"])["dispatch.json"]
    intake = {
        "manifest": {"path": "dispatch.json", "sha256": dispatch_digest},
        "outputs": ["motion.txt"], "acceptance_inputs": pins,
        "acceptance": {"checks": [{"script": "check.py"}], "timeout_seconds": 15,
                       "candidate_files": ["motion.txt"], "baseline_files": ["spec.txt"]},
    }
    _write_json(root / "intake.json", intake)


def _report(verdict, summary, **fields):
    return "report", {"verdict": verdict, "summary": summary, **fields}


def _respond(messages):
    prompt = messages[0]["content"]
    template = re.search(r"模板 (\w+)，", prompt)[1]
    replies = [item["content"] for item in messages if item["role"] == "tool"]
    if template == "implementation":
        content = "jumped" if "Broken motion" in prompt else "settled gradually"
        return tool_chunks([("write_file", {"path": "motion.txt", "content": content}),
                            _report("PASS", "Wrote motion candidate", artifacts=["motion.txt"])])
    if template == "verification":
        if not replies:
            return tool_chunks([("run_checks", {})])
        if replies[-1].startswith("验收总结果：PASS"):
            return tool_chunks([_report("PASS", "Passed motion check", include_check_receipt=True)])
        return tool_chunks([_report("FAIL", "Observed an immediate jump")])
    if template == "integration":
        return tool_chunks([("write_delivery_manifest", {"path": "delivery.json"}),
                            _report("PASS", "Published checked bytes", artifacts=["delivery.json"])])
    assert template == "lead"
    if "Skipping verification" in prompt:
        return tool_chunks([_report("PASS", "Claimed delivery without checking anything")])
    workspace = Path(re.search(r"^workspace=(.+)$", prompt, re.M)[1])
    intake = json.loads((workspace / "intake.json").read_text(encoding="utf-8"))
    if not replies:
        return tool_chunks([("spawn_batch", {"manifest": intake["manifest"], "wait": True})])
    if len(replies) == 1:
        return tool_chunks([("spawn", {"template": "verification", "task": "Check candidate", "wait": True,
                                       "required_inputs": [*intake["acceptance_inputs"], *intake["outputs"]]})])
    if len(replies) == 2:
        return tool_chunks([("read_worker_report", {"worker_id": "n003-verification"})])
    if len(replies) == 3:
        checked = json.loads(replies[-1])
        receipt = checked.get("check_receipt")
        if not receipt:
            return tool_chunks([_report("FAIL", "Motion checker blocked integration")])
        return tool_chunks([("spawn", {"template": "integration", "task": "Publish candidate", "wait": True,
                                       "required_check_receipt": {"worker_id": "n003-verification",
                                                                  "delivery": receipt["delivery"],
                                                                  "baseline": receipt["baseline"],
                                                                  "candidate_files": intake["outputs"]},
                                       "required_outputs": ["delivery.json"], "report_required_outputs": True,
                                       "require_output_changes": True})])
    return tool_chunks([_report("PASS", "Published this project's candidate", artifacts=["delivery.json"])])


def test_generic_project_delivery_keeps_receipt_failures_local(tmp_path):
    workspace_root = tmp_path / "projects"
    workspace_root.mkdir()
    workflow = workspace_root / "workflow"
    shutil.copytree(PACKAGE, workflow, ignore=shutil.ignore_patterns("__pycache__"))
    projects = []
    for slug, task in (("catalog", "Smooth motion"), ("conduit", "Broken motion"),
                       ("overclaim", "Skipping verification")):
        seed = workspace_root / slug
        _seed(seed, task)
        projects.append({"id": slug, "goal": task, "seed": {"path": slug, "sha256": tree_sha256(seed)}})
    manifest = workspace_root / "batch.json"
    _write_json(manifest, {"version": 1, "workflow": {"path": "workflow", "sha256": tree_sha256(workflow)},
                           "projects": projects,
                           "publication": {"template": "integration", "manifest": "delivery.json"}})
    manager = RunManager(tmp_path / "runs", tmp_path / "workflow-store", lambda: FakeProvider(_respond),
                         external_tools_factory=build, guard=Policy(tmp_path).check, max_active_runs=2)
    batch = RunBatch(manager)
    initial = batch.submit(manifest, expected_sha256=file_fingerprints(workspace_root, ["batch.json"])["batch.json"])

    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        state = batch.status(initial["id"])
        results = {item["id"]: item for item in state["projects"]}
        if {item["status"] for item in results.values()} <= {"done", "failed", "partial"}:
            break
        time.sleep(0.1)
    assert results["catalog"]["status"] == "done", results
    assert results["conduit"]["status"] == "failed", results
    assert results["overclaim"]["status"] == "failed" and results["overclaim"]["verdict"] == "PASS", results
    successful = manager.runs_root / results["catalog"]["run_id"]
    failed = manager.runs_root / results["conduit"]["run_id"]
    assert successful != failed
    assert all(not (workspace_root / project["id"] / "motion.txt").exists() for project in projects)
    assert not (failed / "workspace" / "delivery.json").exists()
    rejected = (failed / "events.jsonl").read_text(encoding="utf-8")
    assert '"template": "integration"' not in rejected
    manifest = json.loads((successful / "workspace" / "delivery.json").read_text(encoding="utf-8"))
    assert manifest["files"] == file_fingerprints(successful / "workspace", ["motion.txt"])
    assert manifest["baseline"]

    store = SimpleNamespace(list_projects=lambda: [], list_sessions=lambda: [])

    def desktop_card():
        cards = workspace_snapshot(store, manager)["batches"][0]["cards"]
        return next(item for item in cards if item["projectId"] == "catalog")

    with patch("forchat.desktop_workspace._run_view", wraps=_run_view) as replay, \
         patch("forchat.run_batch.publication_proof", wraps=publication_proof) as verify:
        assert desktop_card()["status"] == "done"
        n, v = replay.call_count, verify.call_count
        assert n == 3 and v > 0
        assert desktop_card()["status"] == "done"
        assert (replay.call_count, verify.call_count) == (n, v)
        batch.status(initial["id"])
        after_cli = verify.call_count
        batch.status(initial["id"])
        assert verify.call_count > after_cli > v
        # Deleting or replacing a dependency changes the cards even without a
        # new journal entry. Restoring the verified bytes recovers the card.
        for path in ("motion.txt", "delivery.json", "spec.txt", "check.py"):
            dependency = successful / "workspace" / path
            original = dependency.read_bytes()
            dependency.unlink()
            assert desktop_card()["status"] == "failed", path
            dependency.write_bytes(original)
            assert desktop_card()["status"] == "done", path
        assert replay.call_count == n

    (successful / "workspace" / "motion.txt").write_text("jumped after publication", encoding="utf-8")
    refreshed = {item["id"]: item for item in batch.status(initial["id"])["projects"]}
    assert refreshed["catalog"]["status"] == "failed"

    (successful / "workspace" / "motion.txt").write_bytes((workspace_root / "catalog" / "spec.txt").read_bytes())
    assert desktop_card()["status"] == "done"
    with (successful / "events.jsonl").open("a", encoding="utf-8") as journal:
        journal.write(json.dumps({"type": "report", "ts": time.time(), "worker_id": "n003-verification",
                                  "delivery": 1, "report": {"verdict": "FAIL", "summary": "receipt withdrawn"}}) + "\n")
    assert desktop_card()["status"] == "failed"

    # Generic batches do not own desktop projects. Dot explicitly registers the cloned projects.
    sessions = SessionStore(tmp_path / "sessions")
    sessions.ensure_projects([{"id": "catalog", "name": "Existing source"}])
    manager.project_tasks = ProjectTasks(manager, sessions)
    manager.project_tasks.bind("catalog", str((workspace_root / "catalog").resolve()))
    assert manager.project_tasks.versions("catalog") == []
    manager.extra_workflow_roots.append(PACKAGE.parent)
    registry = WorkflowRegistry(PACKAGE.parent, tmp_path / "installed", tmp_path / "registry.json")
    session = sessions.create("Dot", personal=True)
    message = sessions.add_message(session["id"], "user", "按已冻结的输入启动两个项目")
    dot = DotDispatch(manager, sessions, registry, message["id"], _workflow_available)
    seed = {"batch_id": initial["id"], "project_id": "catalog"}
    tasks = manager.project_tasks
    with patch("forchat.project_tasks.monotonic", return_value=10), patch(
        "forchat.project_versions.freeze_version_evidence", side_effect=PermissionError("archive unavailable"),
    ) as archive:
        picked = dot.submit("project-delivery", [
            {"name": "Published project", "goal": "Smooth motion", "seed": seed},
            {"name": "Rejected project", "goal": "Skipping verification", "seed": seed},
        ])
        good, bad = picked["projects"]
        deadline = time.monotonic() + 25
        while any(manager._queued_state(item["run_id"]) in ("queued", "running") for item in (good, bad)):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        project_id, published_id = good["project_id"], good["run_id"]
        assert tasks.versions(project_id) == []
        projected_batch = batch.status(picked["batch_id"])
        awaiting_archive = next(item for item in projected_batch["projects"] if item["id"] == project_id)
        assert projected_batch["status"] == "running" and awaiting_archive["status"] == "pending"
        assert "proof" not in awaiting_archive and not batch.can_retry(awaiting_archive, published_id)
        assert archive.call_count == 1
        pending = tasks._state(tasks._directory(project_id))
        assert pending.get("batch_checked_run_id") is None and pending.get("last_rejection") is None
    with patch("forchat.project_tasks.monotonic", return_value=16):
        recovered = next(item for item in batch.status(picked["batch_id"])["projects"] if item["id"] == project_id)
        assert recovered["status"] == "done" and recovered.get("proof")
        assert tasks._state(tasks._directory(project_id))["accepted_run_id"] == published_id
        version, = tasks.versions(project_id)
    assert version["number"] == 1 and version["run_id"] == published_id
    assert tasks.binding(project_id)["source"] is None
    assert tasks.versions(bad["project_id"]) == []
    assert tasks.binding(bad["project_id"]) is None
    snapshot, record = tasks.accepted_version(project_id, published_id)
    proof = record["publication"]
    assert proof["files"] == file_fingerprints(snapshot, ["motion.txt"])
    assert proof["manifest_sha256"] == sha256((snapshot / "delivery.json").read_bytes()).hexdigest()
    binding_file = tasks._directory(project_id) / "binding.json"
    persisted = json.loads(binding_file.read_text(encoding="utf-8"))
    del persisted["versions"]
    _write_json(binding_file, persisted)
    assert tasks.accepted_version(project_id, published_id)[1]["publication"] == proof

    proof_file = binding_file.parent / "evidence" / published_id / "project-version.json"
    original_proof = json.loads(proof_file.read_text(encoding="utf-8"))
    mismatched_proof = {**original_proof, "publication": {**proof, "manifest_sha256": "0" * 64}}
    _write_json(proof_file, mismatched_proof)
    _write_json(binding_file, persisted)
    assert "publication" not in tasks.accepted_version(project_id, published_id)[1]
    _write_json(proof_file, original_proof)
    _write_json(binding_file, persisted)

    (manager.runs_root / published_id / "workspace" / "motion.txt").write_text("changed", encoding="utf-8")
    tasks.accept_batch_version(project_id, picked["batch_id"], published_id)
    assert tasks.versions(project_id) == [version]

    def accepted_batch_project():
        record = batch.status(picked["batch_id"])
        return next(item for item in record["projects"] if item["id"] == project_id)

    accepted = accepted_batch_project()
    assert accepted["status"] == "done" and accepted["proof"] == proof
    published_run = manager.runs_root / published_id
    retired_run = published_run.rename(published_run.with_name("retired-published-run"))
    try:
        assert accepted_batch_project() == accepted
        workbench = workspace_snapshot(sessions, manager)
        row = next(item for item in workbench["projects"] if item["id"] == project_id)
        attempt = next(item for item in row["runs"] if item["id"] == published_id)
        assert attempt["status"] == "done" and attempt["hasManifest"] and not attempt["canRetry"]
        with pytest.raises(ValueError, match="项目当前状态不能重试：done"):
            batch.retry(picked["batch_id"], project_id, expected_run_id=published_id)
        assert tasks.accepted_version(project_id, published_id)[1]["publication"] == proof

        previews = ProjectPreviews(sessions, tasks)

        def version_request(path):
            handler = Mock(path=path, wfile=io.BytesIO())
            assert versions_get(handler, path, previews)
            return handler

        inventory_url = f"/projects/{project_id}/versions"
        response = version_request(inventory_url)
        status, inventory = response._json.call_args.args
        assert status == 200
        registered_version, = inventory["versions"]
        published_manifest = registered_version["publicationManifest"]
        assert published_manifest["path"] == f"workspace/{proof['manifest']}"
        assert published_manifest["sha256"] == proof["manifest_sha256"]
        assert published_manifest in registered_version["artifacts"]
        archived_file = snapshot / proof["manifest"]
        manifest_original = archived_file.read_bytes()
        downloaded = version_request(published_manifest["url"])
        downloaded.send_response.assert_called_once_with(200)
        assert downloaded.wfile.getvalue() == manifest_original
        try:
            archived_file.write_bytes(b"replaced since publication")
            assert version_request(published_manifest["url"])._json.call_args.args[0] == 409
        finally:
            archived_file.write_bytes(manifest_original)

        binding_original = binding_file.read_bytes()
        try:
            variant = json.loads(binding_original)
            archived_version, = variant["versions"]
            registration = next(item for item in archived_version["artifacts"]
                                if item["path"] == published_manifest["path"])
            archived_version["artifacts"].append({**registration, "path": "workspace/other/delivery.json"})
            registration["sha256"] = "0" * 64
            _write_json(binding_file, variant)
            broken_version, = version_request(inventory_url)._json.call_args.args[1]["versions"]
            assert broken_version["publicationManifest"] is None
        finally:
            binding_file.write_bytes(binding_original)
    finally:
        retired_run.rename(published_run)

    publish = tasks._publish

    def change_before_archive(directory, run, *args, **kwargs):
        name = next(item["name"] for item in sessions.list_projects() if item["id"] == directory.name)
        if name == "Archive conflict":
            stale = directory / "versions" / run.name
            stale.mkdir(parents=True)
            (stale / "different.txt").write_text("unrelated staged version", encoding="utf-8")
        else:
            (run / "workspace" / "check.py").write_text("# Changed after signed verification\n", encoding="utf-8")
        return publish(directory, run, *args, **kwargs)

    revised = sessions.add_message(session["id"], "user", "开始新一批交付")
    second_dispatch = DotDispatch(manager, sessions, registry, revised["id"], _workflow_available)
    with patch.object(tasks, "_publish", side_effect=change_before_archive):
        batch_with_change = second_dispatch.submit("project-delivery", [
            {"name": "Changed baseline", "goal": "Smooth motion", "seed": seed},
            {"name": "No verification", "goal": "Skipping verification", "seed": seed},
            {"name": "Archive conflict", "goal": "Smooth motion", "seed": seed},
        ])
        changed, unverified, conflict = batch_with_change["projects"]
        deadline = time.monotonic() + 25
        while any(manager._queued_state(item["run_id"]) in ("queued", "running")
                  for item in (changed, unverified, conflict)):
            assert time.monotonic() < deadline
            time.sleep(0.05)
    assert manager.status(changed["run_id"])["status"] == "done"
    assert tasks.versions(changed["project_id"]) == []
    rejected = tasks._state(tasks._directory(changed["project_id"]))["last_rejection"]
    assert "验收基准" in rejected["reason"]
    assert tasks.versions(project_id) == [version]

    conflict_id, conflicting_run = conflict["project_id"], conflict["run_id"]
    assert tasks.versions(conflict_id) == []
    assert manager.status(conflicting_run)["status"] == "done"
    batch_id = batch_with_change["batch_id"]

    def batch_project(record):
        return next(item for item in record["projects"] if item["id"] == conflict_id)

    rejected = batch_project(batch.status(batch_id))
    assert rejected["status"] == "failed" and "已暂存" in rejected["error"]
    retried = batch_project(batch.retry(batch_id, conflict_id, expected_run_id=conflicting_run))
    assert retried["run_id"] != conflicting_run and retried["attempts"][-1]["retry_of"] == conflicting_run
    deadline = time.monotonic() + 25
    while manager._queued_state(retried["run_id"]) in ("queued", "running"):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert [row["run_id"] for row in tasks.versions(conflict_id)] == [retried["run_id"]]
    restored_attempts = batch_project(batch.status(batch_id))["attempts"]
    assert [item["status"] for item in restored_attempts] == ["failed", "done"]
    assert "已暂存" in restored_attempts[0]["error"]

    maintenance = manager.workflows_root / "project-maintenance"
    maintenance.mkdir(parents=True)
    _write_json(maintenance / "workflow.json", {
        "name": maintenance.name, "entry": "root", "workers": {"root": {"role": "Maintain"}},
    })

    def inherit_seed(package, seed_path, goal, run_id, **options):
        assert (seed_path / "motion.txt").read_bytes() == b"settled gradually"
        assert published_id in goal
        return {"status": "queued"}

    with patch.object(manager, "start_prepared", side_effect=inherit_seed):
        next_run = tasks.submit(project_id, "Continue the verified project")
    assert next_run["base_run_id"] == published_id
    assert next_run["base_sha256"] == version["accepted_sha256"]


def test_cover_work_requires_current_receipt_from_the_cover_check(tmp_path):
    root = tmp_path / "workspace"
    _seed(root, "Cover-dependent project")
    workspace = RunWorkspace.at(root)
    cover = workspace.root / "cover.bin"
    cover.write_bytes(b"original fixture bytes")
    check = workspace.root / "cover_check.py"
    check.write_text(
        "from pathlib import Path\n"
        "assert Path('cover.bin').read_bytes() == b'original fixture bytes'\n",
        encoding="utf-8",
    )
    intake_path = workspace.root / "intake.json"
    intake = json.loads(intake_path.read_text(encoding="utf-8"))
    intake["cover_acceptance"] = {
        "checks": [{"script": "cover_check.py"}],
        "candidate_files": ["cover.bin"],
        "baseline_files": [],
        "timeout_seconds": 15,
    }
    _write_json(intake_path, intake)
    spawn = {"template": "cover_implementation", "task": "Use the approved cover",
             "required_outputs": ["cover-layout.txt"], "report_required_outputs": True, "wait": True}
    checked_id = "n002-cover_verification"
    received = []

    def respond(messages):
        template = re.search(r"模板 (\w+)，", messages[0]["content"])[1]
        replies = [item["content"] for item in messages if item["role"] == "tool"]
        if template == "cover_verification":
            return tool_chunks([_report("PASS", "Verified", include_check_receipt=True)] if replies
                               else [("run_checks", {})])
        if template == "cover_implementation":
            received.append(messages[0]["content"])
            return tool_chunks([("write_file", {"path": "cover-layout.txt", "content": "cover.bin"}),
                                _report("PASS", "Implemented", artifacts=["cover-layout.txt"]),
                                ("write_file", {"path": "cover.bin", "content": "changed after approval"})])
        if not replies:
            return tool_chunks([("spawn", spawn)])
        if len(replies) == 1:
            return tool_chunks([("spawn", {"template": "cover_verification", "task": "Check cover", "wait": True})])
        if len(replies) == 2:
            return tool_chunks([("read_worker_report", {"worker_id": checked_id})])
        if len(replies) in (3, 4):
            report = json.loads(replies[2])["check_receipt"]
            cover.write_bytes(b"changed" if len(replies) == 3 else b"original fixture bytes")
            return tool_chunks([("spawn", {**spawn, "required_check_receipt": {
                "worker_id": checked_id, "delivery": report["delivery"],
                "baseline": report["baseline"], "candidate_files": ["cover.bin"],
            }})])
        return tool_chunks([_report("PASS", "Handoff exercised")])

    tools = build()
    workflow = WorkflowDef.load(PACKAGE / "workflow.json", known_tools=set(tools))
    runtime = Runtime(workflow, FakeProvider(respond), tmp_path / "run",
                      workspace=workspace, external_tools=tools, guard=Policy(workspace.root).check)
    try:
        lead = runtime.start("Use only the cover that passed the fixed check.")
        assert lead.report.verdict == "PASS"
        rejected = runtime.log.query(type="spawn_rejected", worker_id=lead.id)
        assert [item["reason"] for item in rejected] == ["check_receipt_required", "check_receipt_unavailable"]
        assert len(received) == 1 and "cover.bin" in received[0]
        assert (workspace.root / "cover-layout.txt").read_text(encoding="utf-8") == "cover.bin"
        implementation, = (worker for worker in runtime.workers.values() if worker.template == "cover_implementation")
        assert implementation.report.verdict == "PASS"
        assert cover.read_bytes() == b"original fixture bytes"
    finally:
        runtime.log.close()
