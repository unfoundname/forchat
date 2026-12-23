"""Generic primitive contract self-check."""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat import subproc
from forchat.isolation import current, isolation_scope
from forchat.primitives import (
    DatabaseClone,
    DecisionRecord,
    DeploymentPlan,
    EnvironmentLease,
    EvalFixture,
    EvalResult,
    Evaluation,
    Evidence,
    EvidenceBundle,
    ExternalJob,
    GateResult,
    InstallReceipt,
    IsolationPolicy,
    PackageSource,
    ReleaseManifest,
    ResourceBudget,
    RollbackPoint,
    RunWorkspace,
    SecretBroker,
    SecretRef,
    SessionTranscript,
    UploadSession,
    WorkerTemplate,
    WorkflowChangeSet,
    WorkflowDef,
)
from forchat.secrets_runtime import redact_secrets, secret_scope


def test_worker_template_roundtrip() -> None:
    from forchat.primitives.worker_catalog import WorkerCatalog

    catalog = WorkerCatalog(entries={"reviewer": {
        "role": "review", "tools": ["report"], "context_tokens": 10000,
    }})
    workflow = WorkflowDef.from_dict({
        "name": "contract-test", "entry": "reviewer",
        "workers": {"reviewer": {"use": "reviewer"}},
    }, base_dir=tmpdir(), worker_catalog=catalog)
    template = workflow.workers["reviewer"]
    assert isinstance(template, WorkerTemplate)
    data = workflow.to_dict()
    restored = WorkflowDef.from_dict(data, base_dir=workflow.base_dir)
    assert restored.workers["reviewer"].role == template.role
    assert restored.workers["reviewer"].tools == template.tools
    assert restored.workers["reviewer"].context_tokens == 10000
    data["workers"]["reviewer"]["unknown"] = 1
    try:
        WorkflowDef.from_dict(data, base_dir=workflow.base_dir)
    except ValueError:
        return
    raise AssertionError("unknown worker field must fail")


def test_evaluation_contracts() -> None:
    fixture = EvalFixture(id="case-1", input={"x": 1}, expected={"score": 1})
    result = EvalResult(fixture_id=fixture.id, score=0.75, verdict="pass", metrics={"recall": 0.8})
    evaluation = Evaluation(subject="worker:reviewer", evaluator="test", score=0.75,
                            verdict="pass", metrics=result.metrics)
    assert evaluation.score == 0.75
    assert result.to_dict()["fixture_id"] == "case-1"
    try:
        EvalResult(fixture_id="x", score=1.5, verdict="pass")
    except ValueError:
        return
    raise AssertionError("score above 1 must fail")


def test_self_repair_template_snapshot_and_tool_signature(tmp_path):
    import pytest

    from forchat.workflows.runtime_tool_specs import ToolSpecsMixin

    checker = {"role": "inspect", "tools": ["report"]}
    data = {"name": "repair", "entry": "author", "workers": {
        "author": {**checker, "self_repair": True}, "checker": checker,
    }}
    snapshot = WorkflowDef.from_dict(data, base_dir=tmp_path).to_dict()
    assert "self_repair" not in snapshot["workers"]["checker"]
    reloaded = WorkflowDef.from_dict(snapshot, base_dir=tmp_path)
    specs = ToolSpecsMixin()
    for name, expected in (("author", True), ("checker", False)):
        tpl = reloaded.workers[name]
        assert tpl.self_repair is expected
        report = next(tool["function"] for tool in specs._tool_specs(tpl) if tool["function"]["name"] == "report")
        props = report["parameters"]["properties"]
        assert ("blocker" in props) is expected
        if expected:
            assert set(props["blocker"]["required"]) == {"reason", "evidence_quote", "resume_when"}
    data["workers"]["author"]["self_repair"] = "true"
    with pytest.raises(ValueError, match="self_repair"):
        WorkflowDef.from_dict(data, base_dir=tmp_path)


def test_environment_and_isolation() -> None:
    isolation = IsolationPolicy(
        filesystem="workspace", network="loopback", process="child",
        read_roots=("workspace",), memory_mb=512,
    )
    lease = EnvironmentLease(
        id="lease-1", kind="storage", endpoint="s3://bucket",
        capabilities=("put", "get"), secret_refs=("oss-key",),
        isolation=isolation, expires_at=time.time() + 60,
    )
    data = lease.to_dict()
    restored = EnvironmentLease.from_dict(data)
    assert restored.isolation.memory_mb == 512
    assert restored.expired(now=time.time() + 120)
    assert SecretRef(name="oss-key", provider="env").to_dict()["name"] == "oss-key"
    assert ResourceBudget(tokens=10, memory_mb=256).to_dict()["tokens"] == 10
    try:
        ResourceBudget(tokens=-1)
    except ValueError:
        return
    raise AssertionError("negative budget must fail")


def test_job_upload_and_release() -> None:
    job = ExternalJob(id="job-1", kind="ingest", status="running", progress=0.5)
    upload = UploadSession(id="up-1", target="video/1", url="https://example", method="PUT")
    evidence = Evidence(id="ev-1", kind="test", status="pass", command="pytest", exit_code=0)
    gate = GateResult(name="unit", status="pass", evidence_ids=("ev-1",))
    bundle = EvidenceBundle(id="bundle-1", release_id="rel-1", items=(evidence,), gates=(gate,), verdict="pass")
    rollback = RollbackPoint(id="rb-1", target="staging", ref="v1")
    deploy = DeploymentPlan(target="production", strategy="canary", steps=("smoke",), rollback=rollback)
    release = ReleaseManifest(id="rel-1", version="1.0.0", commit="abc", evidence_id=bundle.id,
                              gates=(gate,), deployment=deploy, artifacts=("report.json",))
    decision = DecisionRecord(id="d-1", question="which db?", chosen="clone",
                              reason="isolated", alternatives=("production",))
    assert job.to_dict()["status"] == "running"
    assert upload.to_dict()["method"] == "PUT"
    assert release.to_dict()["deployment"]["rollback"]["id"] == "rb-1"
    assert decision.to_dict()["chosen"] == "clone"


def test_authoring_and_install() -> None:
    change = WorkflowChangeSet(
        workflow_id="demo", base_version="1.0.0", new_version="1.1.0",
        kind="patch", changed_files=("prompts/root.md",), validation="passed",
    )
    transcript = SessionTranscript(
        id="session-1", source="forchat",
        messages=({"role": "user", "content": "hi"},), redacted=True,
    )
    source = PackageSource(kind="git", url="https://example/repo.git", ref="v1", commit="abc")
    receipt = InstallReceipt(package_id="demo", version="1.1.0", source=source,
                             checks=("test",), permissions=("filesystem",))
    assert change.to_dict()["kind"] == "patch"
    assert transcript.to_dict()["redacted"] is True
    assert receipt.to_dict()["source"]["commit"] == "abc"


def test_workspace_and_execution_isolation() -> None:
    workspace = RunWorkspace.temporary()
    try:
        one = workspace.worker_dir("alpha")
        two = workspace.worker_dir("beta")
        assert one != two and one.is_dir() and two.is_dir()
        assert workspace.workers["alpha"] == one
        try:
            workspace.worker_dir("../escape")
        except ValueError:
            pass
        else:
            raise AssertionError("unsafe worker id must fail")
    finally:
        workspace.cleanup()
    assert not workspace.root.exists()

    policy = IsolationPolicy(process="none")
    with isolation_scope(policy):
        assert current() is policy
        try:
            subproc.run(["python", "-c", "print(1)"], cwd=Path.cwd(), timeout=5)
        except subproc.SandboxUnavailable:
            pass
        else:
            raise AssertionError("process=none must reject execution")
    network = IsolationPolicy(network="none")
    with isolation_scope(network):
        sandbox_cwd = Path(tmpdir())
        try:
            result = subproc.run(
                [sys.executable, "-c", "print('NET-NONE')"],
                cwd=sandbox_cwd, timeout=60,
            )
        except subproc.SandboxUnavailable:
            if sys.platform == "win32":
                raise
        else:
            assert "NET-NONE" in result.stdout
    assert current() is None


def test_secret_broker_and_database_clone() -> None:
    now = [100.0]
    broker = SecretBroker(clock=lambda: now[0])
    broker.put("oss", "s3cr3t", scope="media")
    lease = broker.lease("oss", scope="media", ttl_seconds=10)
    assert broker.resolve(lease.handle, scope="media") == "s3cr3t"
    try:
        broker.resolve(lease.handle, scope="other")
    except PermissionError:
        pass
    else:
        raise AssertionError("scope mismatch must fail")
    now[0] = 200.0
    try:
        broker.resolve(lease.handle, scope="media")
    except PermissionError:
        pass
    else:
        raise AssertionError("expired lease must fail")
    assert "s3cr3t" not in repr(broker)
    clone = DatabaseClone(source_ref="source", target_ref="target", row_limit=100)
    assert clone.to_dict()["row_limit"] == 100


def test_secret_scope_at_execution_boundary() -> None:
    with secret_scope({"FORCHAT_TEST_SECRET": "injected"}):
        result = subproc.run(
            [sys.executable, "-c",
             "import os; print(os.environ.get('FORCHAT_TEST_SECRET', 'missing'))"],
            cwd=Path(tmpdir()), timeout=30,
        )
        assert redact_secrets("value=injected") == "value=«redacted»"
    assert "injected" in result.stdout


def main() -> int:
    return run("通用原语自检", [
        ("WorkerTemplate", test_worker_template_roundtrip),
        ("Evaluation", test_evaluation_contracts),
        ("Environment / Isolation", test_environment_and_isolation),
        ("Job / Evidence / Release", test_job_upload_and_release),
        ("Authoring / Install", test_authoring_and_install),
        ("Workspace / 子进程隔离", test_workspace_and_execution_isolation),
        ("SecretBroker / DatabaseClone", test_secret_broker_and_database_clone),
        ("Secret scope 执行边界", test_secret_scope_at_execution_boundary),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
