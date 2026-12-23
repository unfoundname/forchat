"""Trusted local batches pin shared orchestration and isolate project attempts."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

import pytest

from forchat.providers import FakeProvider, tool_chunks
from forchat.run_batch import RunBatch, tree_sha256
from forchat.server_manager import RunManager
from forchat.tool_bridge import build


def _write(path: Path, value: dict) -> str:
    payload = json.dumps(value).encode("utf-8")
    path.write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


def _inputs(tmp_path, *, scoped=False, publication=False):
    package = tmp_path / "workflow"
    package.mkdir()
    (package / "role.md").write_text("Original pinned role", encoding="utf-8")
    worker = {"tools": ["read", "report"], "role_file": "role.md"}
    workers = {"lead": worker}
    if publication:
        worker.update(tools=["read_worker_report", "spawn", "report"], can_spawn=["verification", "integration"])
        workers.update({
            "verification": {"role": "Check the candidate", "tools": ["run_checks", "report"],
                             "require_checks": True,
                             "check_scope_source": {"path": "intake.json", "key": "acceptance"}},
            "integration": {"role": "Publish the checked candidate", "tools": ["write_file", "report"],
                            "require_check_receipt": True,
                            "check_scope_source": {"path": "intake.json", "key": "acceptance"}},
        })
    if scoped:
        worker.update(tools=["run_checks", "report"], require_checks=True,
                      check_scope_source={"path": "intake.json", "key": "acceptance"})
    _write(package / "workflow.json", {
        "name": "batch-fixture", "entry": "lead", "limits": {"shared_workspace": True},
        "workers": workers,
    })
    projects = []
    for name in ("alpha", "beta"):
        seed = tmp_path / "seeds" / name
        seed.mkdir(parents=True)
        (seed / "candidate.txt").write_text(name, encoding="utf-8")
        if scoped or publication:
            (seed / "check.py").write_text(
                f"from pathlib import Path\nassert Path('candidate.txt').read_text() == {name!r}\n",
                encoding="utf-8",
            )
            _write(seed / "intake.json", {"acceptance": {
                "checks": [{"script": "check.py"}], "candidate_files": ["candidate.txt"], "timeout_seconds": 10,
            }})
        projects.append({"id": name, "goal": f"build {name}",
                         "seed": {"path": f"seeds/{name}", "sha256": tree_sha256(seed)}})
    return {"version": 1, "workflow": {"path": "workflow", "sha256": tree_sha256(package)}, "projects": projects}


def _wait(batch: RunBatch, batch_id: str) -> dict:
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        status = batch.status(batch_id)
        if status["status"] != "running":
            return status
        time.sleep(0.03)
    raise AssertionError(status)


def _run_manager(tmp_path, respond):
    return RunManager(runs_root=tmp_path / "runs", workflows_root=tmp_path,
                      provider_factory=lambda: FakeProvider(respond), external_tools_factory=build,
                      max_active_runs=1, max_runs_per_workflow=1)


def test_project_retry_preserves_success_and_frozen_inputs(tmp_path):
    data = _inputs(tmp_path)
    manifest = tmp_path / "batch.json"
    pin = _write(manifest, data)
    gate = threading.Event()
    first_beta = True

    def respond(messages):
        nonlocal first_beta
        assert "Original pinned role" in messages[0]["content"]
        goal = next(message["content"] for message in messages if message["role"] == "user")
        name = "alpha" if "build alpha" in goal else "beta"
        tool = next((message["content"] for message in messages if message["role"] == "tool"), None)
        if tool is None:
            assert gate.wait(timeout=5)
            return tool_chunks([("read", {"path": "candidate.txt"})])
        assert name in tool and "source changed" not in tool
        if name == "beta" and first_beta:
            first_beta = False
            verdict = "FAIL"
        else:
            verdict = "PASS"
        return tool_chunks([("report", {"verdict": verdict, "summary": name})])

    batch = RunBatch(_run_manager(tmp_path, respond))
    try:
        initial = batch.submit(manifest, expected_sha256=pin)
        assert [row["status"] for row in initial["projects"]] == ["running", "queued"]
        observer = RunBatch(_run_manager(tmp_path, respond))
        assert [row["status"] for row in observer.status(initial["id"])["projects"]] == ["running", "queued"]
        with pytest.raises(ValueError, match="不能重试"):
            observer.retry(initial["id"], "beta")
    finally:
        gate.set()
    first = _wait(batch, initial["id"])
    alpha, beta = first["projects"]
    assert first["status"] == "partial"
    assert [(row["status"], row["verdict"]) for row in (alpha, beta)] == [("done", "PASS"), ("failed", "FAIL")]
    with pytest.raises(ValueError, match="不能重试"):
        batch.retry(initial["id"], "alpha")

    (tmp_path / "workflow" / "role.md").write_text("source changed", encoding="utf-8")
    (tmp_path / "seeds" / "beta" / "candidate.txt").write_text("source changed", encoding="utf-8")
    fresh = RunBatch(_run_manager(tmp_path, respond))
    assert fresh.status(initial["id"])["projects"][1]["run_id"] == beta["run_id"]
    with pytest.raises(ValueError, match="最近一次失败运行"):
        fresh.retry(initial["id"], "beta", expected_run_id=alpha["run_id"])
    replay = {"expected_run_id": beta["run_id"], "request_id": "same-operation"}
    started = fresh.retry(initial["id"], "beta", **replay)
    assert fresh.retry(initial["id"], "beta", **replay)["projects"][1]["run_id"] == started["projects"][1]["run_id"]
    second = _wait(fresh, initial["id"])
    assert second["status"] == "done"
    assert second["projects"][0]["attempts"] == alpha["attempts"]
    retries = second["projects"][1]["attempts"]
    assert [row["status"] for row in retries] == ["failed", "done"]
    assert retries[-1]["retry_of"] == beta["run_id"]
    assert len({row["run_id"] for row in retries}) == 2
    assert all((tmp_path / "runs" / row["run_id"] / "workspace" / "candidate.txt").read_text() == "beta"
               for row in retries)


def test_intake_is_staged_before_runtime_freezes_check_scope(tmp_path):
    data = _inputs(tmp_path, scoped=True)
    manifest = tmp_path / "batch.json"
    pin = _write(manifest, data)

    def respond(messages):
        if not any(message["role"] == "tool" for message in messages):
            return tool_chunks([("run_checks", {})])
        return tool_chunks([("report", {"verdict": "PASS", "summary": "verified", "include_check_receipt": True})])

    batch = RunBatch(_run_manager(tmp_path, respond))
    first = batch.submit(manifest, expected_sha256=pin)
    result = _wait(batch, first["id"])
    assert result["status"] == "done", result
    baselines = set()
    for project in result["projects"]:
        run = tmp_path / "runs" / project["run_id"]
        frozen = json.loads((run / "check-scopes.json").read_text(encoding="utf-8"))["lead"]
        assert frozen["scope"]["timeout_seconds"] == 10
        baselines.add(frozen["baseline"])
        assert (run / "workspace" / "candidate.txt").read_text() == project["id"]
    assert len(baselines) == 2


def test_pin_and_invalid_seed_do_not_launch_wrong_project(tmp_path):
    data = _inputs(tmp_path)
    manifest = tmp_path / "batch.json"
    pin = _write(manifest, data)
    batch = RunBatch(_run_manager(tmp_path, lambda _: tool_chunks([("report", {"verdict": "PASS", "summary": "ok"})])))
    with pytest.raises(ValueError, match="SHA-256"):
        batch.submit(manifest, expected_sha256="0" * 64)
    (tmp_path / "seeds" / "beta" / "candidate.txt").write_text("changed", encoding="utf-8")
    batch_id = batch.submit(manifest, expected_sha256=pin)["id"]
    result = _wait(batch, batch_id)
    alpha, beta = result["projects"]
    assert alpha["status"] == "done"
    assert beta["status"] == "failed" and beta["run_id"] is None and "哈希" in beta["error"]
    with pytest.raises(ValueError, match="冻结输入"):
        batch.retry(batch_id, "beta")
    assert len(list((tmp_path / "runs").glob("batch-*"))) == 1


def test_pending_frozen_seed_can_retry_after_interrupted_submission(tmp_path, monkeypatch):
    data = _inputs(tmp_path)
    manifest = tmp_path / "batch.json"
    pin = _write(manifest, data)

    def respond(_):
        return tool_chunks([("report", {"verdict": "PASS", "summary": "done"})])

    batch = RunBatch(_run_manager(tmp_path, respond))
    launch = batch._launch

    def interrupted(directory, record, project):
        if project["id"] == "beta":
            raise KeyboardInterrupt
        launch(directory, record, project)

    monkeypatch.setattr(batch, "_launch", interrupted)
    with pytest.raises(KeyboardInterrupt):
        batch.submit(manifest, expected_sha256=pin)
    batch_id = next(batch.root.iterdir()).name
    first = _wait(batch, batch_id)
    assert first["projects"][1]["status"] == "interrupted"
    assert first["projects"][1]["attempts"] == []
    (tmp_path / "seeds" / "beta" / "candidate.txt").write_text("newer authoring input", encoding="utf-8")
    fresh = RunBatch(_run_manager(tmp_path, respond))
    fresh.retry(batch_id, "beta")
    second = _wait(fresh, batch_id)
    assert second["status"] == "done"
    assert second["projects"][0]["run_id"] == first["projects"][0]["run_id"]
    beta_run = tmp_path / "runs" / second["projects"][1]["run_id"]
    assert (beta_run / "workspace" / "candidate.txt").read_text() == "beta"


def test_publication_requires_current_integrator_receipt_and_exact_manifest(tmp_path):
    data = _inputs(tmp_path, publication=True)
    data["publication"] = {"template": "integration", "manifest": "delivery.json"}
    manifest = tmp_path / "batch.json"
    pin = _write(manifest, data)
    delivery = {}

    def respond(messages):
        prompt = messages[0]["content"]
        replies = [message["content"] for message in messages if message["role"] == "tool"]
        if "模板 verification，" in prompt:
            if not replies:
                return tool_chunks([("run_checks", {})])
            return tool_chunks([("report", {"verdict": "PASS", "include_check_receipt": True,
                                            "summary": "verified"})])
        if "模板 integration，" in prompt:
            if not replies:
                return tool_chunks([("write_file", {"path": "delivery.json", "content": json.dumps(delivery)})])
            return tool_chunks([("report", {"verdict": "PASS", "summary": "published",
                                            "artifacts": ["delivery.json"]})])
        if any(message["role"] == "user" and "build beta" in message["content"] for message in messages):
            return tool_chunks([("report", {"verdict": "PASS", "summary": "unproven"})])
        if not replies:
            return tool_chunks([("spawn", {"template": "verification", "task": "Check", "wait": True})])
        if len(replies) == 1:
            return tool_chunks([("read_worker_report", {"worker_id": "n002-verification"})])
        if len(replies) == 2:
            receipt = json.loads(replies[-1])["check_receipt"]
            delivery.update(baseline=receipt["baseline"], files=receipt["candidate_files"])
            return tool_chunks([("spawn", {
                "template": "integration", "task": "Publish", "wait": True,
                "required_check_receipt": {"worker_id": "n002-verification", "delivery": receipt["delivery"],
                                           "baseline": receipt["baseline"],
                                           "candidate_files": list(receipt["candidate_files"])},
                "required_outputs": ["delivery.json"], "report_required_outputs": True,
            })])
        return tool_chunks([("report", {"verdict": "PASS", "summary": "released", "artifacts": ["delivery.json"]})])

    batch = RunBatch(_run_manager(tmp_path, respond))
    batch_id = batch.submit(manifest, expected_sha256=pin)["id"]
    result = _wait(batch, batch_id)
    alpha, beta = result["projects"]
    assert alpha["status"] == "done", alpha
    assert alpha["proof"]["worker_id"] == "n003-integration"
    assert alpha["proof"]["verification_worker_id"] == "n002-verification"
    assert alpha["proof"]["files"] == delivery["files"]
    assert beta["status"] == "failed" and beta["verdict"] == "PASS" and "整合" in beta["error"]

    workspace = tmp_path / "runs" / alpha["run_id"] / "workspace"
    release_manifest = workspace / "delivery.json"
    assert alpha["proof"]["manifest_sha256"] == hashlib.sha256(release_manifest.read_bytes()).hexdigest()
    _write(release_manifest, {**delivery, "extra": "not part of the contract"})
    corrupt = batch.status(batch_id)["projects"][0]
    assert corrupt["status"] == "failed" and "发布清单" in corrupt["error"]

    _write(release_manifest, delivery)
    (workspace / "candidate.txt").write_text("changed after publication", encoding="utf-8")
    stale = batch.status(batch_id)["projects"][0]
    assert stale["status"] == "failed" and "验收回执已失效" in stale["error"]


def test_publication_target_requires_receipt(tmp_path):
    data = _inputs(tmp_path)
    data["publication"] = {"template": "lead", "manifest": "delivery.json"}
    manifest = tmp_path / "batch.json"
    pin = _write(manifest, data)
    batch = RunBatch(_run_manager(tmp_path, lambda _: []))
    with pytest.raises(ValueError, match="require_check_receipt"):
        batch.submit(manifest, expected_sha256=pin)
    assert not list((tmp_path / "runs").glob("batch-*"))
