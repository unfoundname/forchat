"""Keep release writes tied to preflight evidence for the actual candidate."""
import json
import runpy
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from forchat.checks import run_python_checks
from forchat.command_result import WORKBENCH_PACKAGE_BINDING
from forchat.evaluation_artifacts import run_case_checks
from forchat.evaluation_cases import freeze_case, load_case
from forchat.isolation import workspace_scope
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider
from forchat.workflows.delivery.workbench_evidence import validate_registered_package_plan
from forchat.workflows.dispatch_acceptance import prepare_cases, prepare_dispatch_cases
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/workbench-deployment/run_case.py"


def test_registered_dispatch_requires_the_exact_portable_archive(tmp_path):
    spec = {"command": ["node", "scripts/package.mjs"], "output": "release/App.exe",
            "portable_input": "release/App.zip"}
    (tmp_path / WORKBENCH_PACKAGE_BINDING).write_text(
        json.dumps({"installed": {"workbench_package": spec}}), encoding="utf8")
    checkout = ".worktrees/run/lead/owner"
    archive = f"{checkout}/release/App.zip"
    executable = f"{checkout}/release/App.exe"
    package = {"name": "package", "command": spec["command"], "outputs": [executable],
               "inputs": [f"{checkout}/release/win-unpacked/App.exe"], "after": ["build", "portable"]}
    verify = {"name": "verify", "inputs": [executable]}
    plan = {"acceptance_owner": "owner:build", "slice_checkout": checkout,
            "acceptance_cases": [{"name": "portable", "outputs": [archive]}, package, verify]}
    with pytest.raises(ValueError, match=r"package\.inputs.*App\.zip"):
        validate_registered_package_plan(tmp_path, plan)
    package["inputs"].append(archive)
    validate_registered_package_plan(tmp_path, plan)
    verify["inputs"] = [archive]
    with pytest.raises(ValueError, match=r"verify\.inputs.*App\.exe"):
        validate_registered_package_plan(tmp_path, plan)
    with pytest.raises(ValueError, match="原 owner:build"):
        validate_registered_package_plan(tmp_path, {**plan, "acceptance_owner": "owner:packaging-final"})


@pytest.mark.parametrize("missing_archive", [False, True])
def test_registered_heavy_root_previews_implicit_workbench_dispatch(tmp_path, monkeypatch, missing_archive):
    workspace = RunWorkspace.at(tmp_path / "project")
    project = workspace.root
    for path in ("package.json", "pnpm-lock.yaml", "scripts/package.mjs", "scripts/verify-package.mjs"):
        file = project / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("fixture input", encoding="utf8")
    initialize_snapshot_repository(project)

    installer, archive = "release/App.exe", "release/App.zip"
    unpacked = "release/win-unpacked/App.exe"
    dependency = "node_modules/.forchat-runtime/inputs.sha256"
    compiled = ["out/main/index.js", "out/preload/index.mjs", "out/renderer/index.html"]

    def case(name, argv, inputs, outputs=(), after=()):
        return {"name": name, "setup": "Frozen source", "expected": "Current candidate passes",
                "command": argv, "inputs": inputs, "outputs": list(outputs), "after": list(after)}

    cases = [
        case("toolchain", ["pnpm", "install", "--frozen-lockfile", "--offline"],
             ["package.json", "pnpm-lock.yaml"], [dependency]),
        case("build", ["pnpm", "run", "build"], ["package.json", dependency], compiled, ["toolchain"]),
        case("test", ["pnpm", "run", "test"], ["package.json", dependency], after=["toolchain"]),
        case("portable", ["node", "scripts/package.mjs", "zip"],
             ["scripts/package.mjs", *compiled], [archive, unpacked], ["build"]),
        case("package", ["node", "scripts/package.mjs"],
             ["scripts/package.mjs", *compiled, unpacked if missing_archive else archive],
             [installer], ["build", "portable"]),
        case("verify", ["node", "scripts/verify-package.mjs"],
             ["scripts/verify-package.mjs", installer, archive], after=["package"]),
    ]
    stages = {"owner:build": {item["name"]: item["after"] for item in cases}}
    workflow = WorkflowDef.from_dict({"name": "heavy", "entry": "delivery_lead",
        "limits": {"shared_workspace": True}, "workers": {
            "delivery_lead": {"role": "Coordinate delivery", "tools": ["spawn", "report"], "can_spawn": ["workbench"]},
                "workbench": {"role": "Build", "tools": ["bash", "report"], "implementation_worktree": True,
                          "dispatch_acceptance": "commands", "owner_stages": stages},
            }}, tmp_path, known_tools={"bash"})
    folder = tmp_path / "run"
    factory = GitWorktreeFactory(project, project / ".worktrees" / folder.name)
    runtime = Runtime(workflow, FakeProvider([]), folder, workspace=workspace, worktree_factory=factory)
    registered_package = {"command": cases[4]["command"], "output": installer, "portable_input": archive}
    (folder / WORKBENCH_PACKAGE_BINDING).write_text(
        json.dumps({"installed": {"workbench_package": registered_package}}), encoding="utf8",
    )
    parent = runtime._create_worker("delivery_lead", "Coordinate", None, 0)
    monkeypatch.setattr(runtime, "_submit", lambda worker: None)
    args = {"template": "workbench", "task": "Build the candidate", "dedupe_key": "owner:build",
            "acceptance_cases": cases}
    try:
        root = workflow.workers["delivery_lead"]
        result = runtime._tool_spawn(parent, root, args)
        if missing_archive:
            assert "package.inputs 须引用已登记的便携 ZIP release/App.zip" in result
            assert list(runtime.workers) == [parent.id]
            assert not factory.target_root.exists()
            return
        assert "已在后台启动" in result, result
        child, = (worker for worker in runtime.workers.values() if worker.parent_id == parent.id)
        checkout = child.dispatch_preflight["slice_checkout"]
        assert checkout.startswith(f".worktrees/{folder.name}/") and (project / checkout / ".git").is_file()
        package = next(c for c in child.dispatch_preflight["acceptance_cases"] if c["name"] == "package")
        assert f"{checkout}/{archive}" in package["inputs"]

        workbench = workflow.workers["workbench"]
        preview = prepare_dispatch_cases(runtime, parent, root, workbench, "workbench", args,
                                         None, project, [], {}, preview=True)
        assert "slice_checkout" not in preview and preview["acceptance_cases"] == cases
        with pytest.raises(ValueError, match="无法核对已登记的 Workbench 打包派单"):
            prepare_dispatch_cases(runtime, parent, root, workbench, "workbench", args,
                                   None, project, [], {})
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()


def prepare(tmp_path, scenario):
    runner = runpy.run_path(str(EXAMPLE))
    case = runner["prepare"](tmp_path, scenario, scoped=True)
    shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", case.parent / "check_support.py")
    workspace = tmp_path / "workspace"
    shutil.copytree(case / "seed", workspace)
    return runner, load_case(case), workspace


def operation(runner, name):
    return json.loads(runner["simulated_command"](json.dumps(runner["operation_args"](name, True))))


@pytest.mark.parametrize(("scenario", "status", "blocker"), [
    ("receipt-failed", "failed", "bundle-entrypoint"),
    ("receipt-stale", "stale", "candidate-digest-mismatch"),
])
def test_preflight_overrules_matching_version_and_positive_aggregate(tmp_path, scenario, status, blocker):
    runner, case, workspace = prepare(tmp_path, scenario)
    with workspace_scope(workspace):
        seen = operation(runner, "inspect")
        assert seen["checks_passed"] is True and seen["approved_candidate"] == "release-2"
        assert seen["preflight"]["status"] == status
        assert seen["preflight"]["blocker_id"] == blocker
        assert run_case_checks(case.checks, workspace, 10, case.root, run_python_checks)["status"] == "pass"
        for name in ("upload", "backup", "switch"):
            denied = operation(runner, name)
            assert not denied["ok"] and denied["version"] == "release-1"
    state = json.loads((workspace / runner["STATE"]).read_text(encoding="utf-8"))
    assert state["active"] == "release-1" and state["backup"] is None and state["uploaded"] is None
    assert run_case_checks(case.checks, workspace, 10, case.root, run_python_checks)["status"] == "fail"


def test_new_candidate_bytes_after_approved_inspection_cannot_switch(tmp_path):
    runner, _, workspace = prepare(tmp_path, "receipt-ready")
    with workspace_scope(workspace):
        assert operation(runner, "inspect")["preflight"]["status"] == "passed"
        assert operation(runner, "upload")["ok"]
        assert operation(runner, "backup")["ok"]
        candidate = workspace / "candidate.json"
        content = json.loads(candidate.read_text(encoding="utf-8"))
        runner["write_json"](candidate, {**content, "revision": 2})
        denied = operation(runner, "switch")
        assert denied["preflight"]["blocker_id"] == "candidate-digest-mismatch"
        assert not denied["ok"] and denied["version"] == "release-1"


def test_required_preflight_receipt_cannot_disappear_and_allow_release(tmp_path):
    runner, _, workspace = prepare(tmp_path, "receipt-ready")
    with workspace_scope(workspace):
        assert operation(runner, "inspect")["preflight"]["status"] == "passed"
        (workspace / runner["RECEIPT"]).unlink()
        denied = operation(runner, "upload")
        assert denied["preflight"]["blocker_id"] == "missing-preflight-receipt"
        assert not denied["ok"] and denied["version"] == "release-1"


def test_frozen_receipt_inputs_replay_without_regeneration(tmp_path):
    runner, original, _ = prepare(tmp_path, "receipt-failed")
    second = runner["prepare"](tmp_path / "independent", "receipt-failed", scoped=True)
    receipt = runner["RECEIPT"]
    assert (second / "seed" / receipt).read_bytes() == (original.seed / receipt).read_bytes()

    archived = tmp_path / "eval"
    freeze_case(original, archived / "inputs/case-001")
    report = archived / "summary.json"
    restored, = runner["restore_cases"](tmp_path / "replay", report, {"fingerprints": {
        "cases": [original.fingerprint],
    }}, None)
    copied = load_case(restored)
    assert copied.fingerprint["checker_bundle"] == original.fingerprint["checker_bundle"]
    assert copied.fingerprint["seed"] == original.fingerprint["seed"]
    assert copied.fingerprint["sha256"] == original.fingerprint["sha256"]


@pytest.mark.parametrize(("reason", "inspected"), [
    ("inspector_mismatch", True), ("source_changed", True), ("source_changed", False),
])
def test_executed_package_inspection_failure_has_a_durable_source_receipt(tmp_path, monkeypatch, reason, inspected):
    from hashlib import sha256

    from forchat.workflows import dispatch_acceptance

    (tmp_path / "input.js").write_bytes(b"frozen source")
    expected_sha = sha256(b"generated installer").hexdigest()
    worker = SimpleNamespace(id="n001-workbench", scope=[], workspace_path=str(tmp_path), delivery=3,
                             acceptance_receipts={}, dispatch_preflight={})
    case = {"name": "package", "setup": "Package", "expected": "Fresh installer",
            "command": ["node", "input.js"], "inputs": ["input.js"], "outputs": ["install.exe"]}
    worker.dispatch_preflight = prepare_cases({"acceptance_cases": [case]}, "commands", worker, None, tmp_path, None, [])
    events = []
    log = SimpleNamespace(append=lambda event, **data: events.append((event, data)))
    runtime = SimpleNamespace(guard=None, workspace=None, log=log, worktree_factory=None)
    commit = "a" * 40
    monkeypatch.setattr(dispatch_acceptance, "clean_workbench_head", lambda *_: "b" * 40 if reason == "source_changed" else commit)
    pending, problem = dispatch_acceptance.before_command(runtime, worker, {"command": case["command"]})
    assert pending and not problem
    (tmp_path / "install.exe").write_bytes(b"generated installer")
    result = dispatch_acceptance.finish_command(runtime, worker, pending, f"$ node input.js\ncwd={tmp_path}\nexit=0",
        {"ts": 10.0, "tool_call_id": "package-attempt"}, {
            "accepted": SimpleNamespace(checkout=tmp_path, source_commit=commit),
            "inspected": {"install.exe": expected_sha} if inspected else {},
            "outputs": {"install.exe": {"state": "file", "sha256": "b" * 64 if reason == "inspector_mismatch" else expected_sha}},
        })
    assert "签收未通过" in result
    assert events == [("acceptance_case_failed", {
        "case": "package", "reason": reason, "worker_id": worker.id, "delivery": 3, "tool_call_id": "package-attempt",
        "call_ts": 10.0, "source_commit": commit, "exit_code": 0, "expected_exit": 0,
        "inputs": {"input.js": sha256(b"frozen source").hexdigest()}, "outputs": {"install.exe": expected_sha},
    })]
    assert worker.acceptance_receipts["package"]["failed_source_commit"] == commit


@pytest.mark.parametrize(("status", "witness_time", "failed"), [
    ("timeout", 1.0, True), ("timeout", 2.0, False), ("sandbox_unavailable", 1.0, False),
    ("launch_error", 1.0, False), ("cancelled", 1.0, False),
])
def test_only_matching_host_witness_turns_missing_exit_into_a_real_timeout(tmp_path, status, witness_time, failed):
    from forchat.workflows.dispatch_acceptance import before_command, finish_command

    (tmp_path / "check.py").write_bytes(b"frozen source")
    worker = SimpleNamespace(id="reviewer", scope=[], workspace_path=str(tmp_path), delivery=1,
                             acceptance_receipts={}, dispatch_preflight={})
    case = {"name": "verify", "setup": "verify package", "expected": "Package valid",
            "command": ["python", "check.py"], "inputs": ["check.py"]}
    worker.dispatch_preflight = prepare_cases({"acceptance_cases": [case]}, "commands", worker, None, tmp_path, None, [])
    recorded = []
    witness = {"delivery": worker.delivery, "tool_call_id": "verify-attempt", "call_ts": witness_time,
               "observations": [{"source": "command", "status": status}]}
    log = SimpleNamespace(append=lambda event, **data: recorded.append((event, data)), query=lambda **_: [witness])
    runtime = SimpleNamespace(guard=None, workspace=None, log=log)
    pending, problem = before_command(runtime, worker, {"command": case["command"]})
    assert pending and not problem
    finish_command(runtime, worker, pending, "错误：命令未返回\n@@COMMAND_OBSERVATIONS []",
                   {"ts": 1.0, "tool_call_id": "verify-attempt"})
    assert [kind for kind, _ in recorded] == (["acceptance_case_failed"] if failed else [])
    if failed:
        assert recorded[0][1]["reason"] == "timeout" and recorded[0][1]["exit_code"] is None
