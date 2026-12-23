"""Previously published receipts remain readable during an isolated installation."""
import json
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Event
from types import SimpleNamespace

import pytest
from heavy_topology_fixtures import legacy_heavy, nested_heavy
from test_worker_workflow_contracts import _workflow

from forchat import heavy_native_review
from forchat.installed_delivery import InstalledDelivery
from forchat.primitives import EventLog, RunWorkspace
from forchat.tool_bridge import build


@pytest.mark.parametrize("topology", ["legacy", "nested", "direct"])
def test_native_inspection_does_not_wait_for_installation(tmp_path, monkeypatch, topology):
    directory = tmp_path / "run"
    workspace = RunWorkspace.at(tmp_path / "workspace")
    setup = tmp_path / "installer.exe"
    setup.write_bytes(b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0offline fixture")
    manifest = {"candidate": "test-candidate", "installer": str(setup),
                "installer_sha256": sha256(setup.read_bytes()).hexdigest(), "payload": {}}
    binding = {"config": str(tmp_path / "config.json"), "isolated_windows_executor": "offline", "project_id": "test"}
    actor = SimpleNamespace(id="reviewer", parent_id="delivery" if topology == "nested" else "entry",
                            template="installed_verify" if topology == "legacy" else "final_verify", delivery=1)
    root = SimpleNamespace(id="entry", parent_id=None, template="root", delivery=1)
    delivery = SimpleNamespace(id="delivery", parent_id=root.id, template="delivery_lead", delivery=1)
    outsider = SimpleNamespace(id="builder", parent_id="entry", template="workbench", delivery=1)
    wrong_parent = delivery.id if topology == "direct" else root.id
    wrong_final = SimpleNamespace(id="other-reviewer", parent_id=wrong_parent, template="final_verify", delivery=1)
    definition = {"direct": lambda: _workflow("heavy"), "nested": nested_heavy, "legacy": legacy_heavy}[topology]()
    runtime = SimpleNamespace(wf=definition, dir=directory, workspace=workspace, log=EventLog(directory),
                              workers={w.id: w for w in (actor, root, delivery, outsider, wrong_final)}, external=build(),
                              worker_context=None, host_bound_tools=set())
    monkeypatch.setattr(heavy_native_review, "registered", lambda *_: binding)
    monkeypatch.setattr(heavy_native_review, "load_installed_adapter",
                        lambda *a, **k: ({"exe": "App.exe", "database": "data.db"}, None, None, None))
    monkeypatch.setattr(heavy_native_review, "bind_isolated_executor", lambda *_: ("offline", None))
    verifying, release, freeze_attempted, frozen = Event(), Event(), Event(), Event()
    png = b"\x89PNG\r\n\x1a\n" + b"receipt snapshot"

    def stage(*args, **kwargs):
        frozen.set()
        return manifest, workspace.root

    def measure(self, candidate, record, plan_hash, past, capture):
        if record["case"] == "in-progress":
            verifying.set()
            assert release.wait(10)
        return {"ok": True, "assertions": [{"step": 1, "status": "passed", "expected": {"op": "inspect"},
                                           "screenshot": capture("snapshot.png", png)}]}

    monkeypatch.setattr(InstalledDelivery, "_measure_inside_executor", measure)

    def invoke(worker, name, **args):
        with runtime.worker_context(worker.id):
            return runtime.external[name][1](json.dumps(args))

    def verify(case):
        plan = {"case": case, "probe": True, "steps": [{"op": "inspect"}]}
        return json.loads(invoke(actor, "verify_installed", candidate=manifest["candidate"], plan=plan))

    def freeze():
        freeze_attempted.set()
        return json.loads(invoke(actor, "freeze_installer"))

    def inspect(prior, orphan):
        details = json.loads(invoke(root, "inspect_acceptance", receipt=prior))
        assert details["case"] == "completed" and details["ok"] is True
        image = invoke(root, "inspect_acceptance", receipt=prior, image=True)
        target = workspace.root / ".forchat-sandbox-tmp" / "receipt-images" / f"{sha256(png).hexdigest()}.png"
        assert image == f"@@IMAGE:{target}@@" and target.read_bytes() == png
        assert "摘要不一致" in invoke(root, "inspect_acceptance", receipt=orphan)
        assert "只授权给本轮独立安装验收实例" in invoke(outsider, "inspect_acceptance", receipt=prior)

    try:
        heavy_native_review.attach_native_review(runtime, {"profile": str(tmp_path), "project_id": "test"}, stage)
        if topology != "legacy":
            assert "verify_installed" in runtime.wf.workers[actor.template].tools
            assert "只授权给本轮独立安装验收实例" in invoke(wrong_final, "freeze_installer")
            assert "只授权给本轮独立安装验收实例" in invoke(root, "freeze_installer")
        assert freeze()["candidate"] == manifest["candidate"]
        prior = verify("completed")["receipt"]
        orphan = "f" * 32
        runtime.log.artifact(f"acceptance-{orphan}.json", b'{"assertions":[]}', preserve_versions=True)
        freeze_attempted.clear()
        frozen.clear()

        with ThreadPoolExecutor(max_workers=3) as pool:
            running = pool.submit(verify, "in-progress")
            try:
                assert verifying.wait(3)
                waiting = pool.submit(freeze)
                assert freeze_attempted.wait(3)
                pool.submit(inspect, prior, orphan).result(timeout=3)
                assert not running.done() and not frozen.is_set()
            finally:
                release.set()
            assert running.result(timeout=3)["ok"] is True
            assert waiting.result(timeout=3)["candidate"] == manifest["candidate"]
        assert frozen.is_set()
    finally:
        runtime.log.close()


def test_final_review_checks_parent_worktree_and_integration_revision(tmp_path, monkeypatch):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    frozen = workspace.root / "delivery"
    frozen.mkdir()
    parent = SimpleNamespace(dispatch_preflight={"slice_checkout": "delivery"})
    worker = SimpleNamespace(parent_id="delivery", dispatch_preflight={"tool_directory": "delivery"})
    runtime = SimpleNamespace(workspace=workspace, workers={"delivery": parent})
    monkeypatch.setattr(heavy_native_review.GitWorktreeFactory, "revision", lambda _path: "b" * 40)
    heavy_native_review.require_same_native_candidate(runtime, worker, "b" * 40)
    with pytest.raises(ValueError, match="整合提交不同"):
        heavy_native_review.require_same_native_candidate(runtime, worker, "a" * 40)
    worker.dispatch_preflight["tool_directory"] = "."
    with pytest.raises(ValueError, match="同一候选工作树"):
        heavy_native_review.require_same_native_candidate(runtime, worker, "b" * 40)
