"""Full Heavy builds the frozen candidate in the entry checkout and still needs independent review."""
from hashlib import sha256
from threading import RLock
from types import SimpleNamespace

import pytest
from test_worker_workflow_contracts import _workflow

from forchat.heavy_check_scope import route_integration
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace
from forchat.primitives.check_receipt import scope_baseline
from forchat.project_candidate import freeze_project_candidate
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build
from forchat.workflows.check_binding import bind_updated_scope
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository


def test_full_heavy_root_runs_only_frozen_project_release_commands(tmp_path):
    workflow = _workflow("heavy")
    workspace = RunWorkspace.at(tmp_path / "workspace")
    project = workspace.root
    (project / "docs").mkdir()
    (project / "docs/surface.json").write_text('{"items":["release"]}', encoding="utf-8")
    (project / "scripts").mkdir()
    (project / "product.txt").write_bytes(b"production fixture")
    (project / ".gitignore").write_text("/bundle\n/archive.zip\n", encoding="utf-8")
    scripts = {
        "build": "Path('bundle').write_bytes(Path('product.txt').read_bytes())",
        "test": "assert Path('product.txt').read_bytes() == b'production fixture'",
        "package": "Path('archive.zip').write_bytes(Path('bundle').read_bytes())",
        "verify": "assert Path('archive.zip').read_bytes() == Path('product.txt').read_bytes()",
        "smoke": "assert Path('archive.zip').stat().st_size > 0",
    }
    for name, statement in scripts.items():
        (project / f"scripts/{name}.py").write_text("from pathlib import Path\n" + statement + "\n", encoding="utf-8")
    initialize_snapshot_repository(project)
    commit = GitWorktreeFactory.revision(project)

    def case(name, *, inputs, outputs=(), after=()):
        command = ["python", "--version"] if name == "toolchain" else ["python", f"scripts/{name}.py"]
        return {"name": name, "command": command, "inputs": list(inputs), "outputs": list(outputs),
                "after": list(after), "setup": f"Run the {name} stage.", "expected": f"{name} succeeds."}

    cases = [
        case("toolchain", inputs=["scripts/build.py"]),
        case("build", inputs=["scripts/build.py", "product.txt"], outputs=["bundle"], after=["toolchain"]),
        case("test", inputs=["scripts/test.py", "product.txt"]),
        case("package", inputs=["scripts/package.py", "bundle"], outputs=["archive.zip"], after=["build"]),
        case("verify", inputs=["scripts/verify.py", "archive.zip", "product.txt"], after=["package"]),
        case("smoke", inputs=["scripts/smoke.py", "archive.zip"], after=["package"]),
    ]
    ad_hoc = ["python", "-c", "from pathlib import Path; Path('ad-hoc.txt').write_text('unapproved')"]
    bad_plan = [{**entry, "command": ad_hoc} if entry["name"] == "build" else entry for entry in cases]
    tracked_output = [{**entry, "outputs": ["bundle", "docs/surface.json"]} if entry["name"] == "build" else entry
                      for entry in cases]
    state = {"name": "release-state", "setup": "Open the produced package.", "expected": "The payload matches the source."}
    scope = {"checks": [{"name": state["name"], "script": "scripts/verify.py"}],
             "candidate_files": ["product.txt", "archive.zip"]}

    def route_scope(runtime, worker, *, signoff=False):
        if worker.template == "root" and worker.check_scope is None:
            bind_updated_scope(runtime, worker, project, scope, [state])

    def call(tool, **args):
        return tool_chunks([(tool, args)])

    accepted = {"verdict": "PASS", "summary": "Verified candidate."}
    passed = call("report", **accepted)
    root_report = call("report", **accepted, case_results={
        state["name"]: {"status": "passed", "observation": "The archive contains the exact payload bytes."},
    })
    script = TemplateResponder({
        "root": [
            call("write_contract", key="release", content="Package the product.", status="frozen", covers=["release"]),
            call("bash", command=cases[1]["command"]),
            call("bash", acceptance_cases=bad_plan),
            call("bash", acceptance_cases=tracked_output),
            call("bash", acceptance_cases=cases),
            call("bash", command=ad_hoc),
            call("bash", command=ad_hoc, diagnostic=True),
            call("bash", command=cases[3]["command"]),
            root_report,
            *(call("bash", command=entry["command"]) for entry in cases),
            call("run_checks"),
            root_report,
            call("spawn", template="final_verify", task="Independently verify", check_scope=scope, wait=True),
            root_report,
        ],
        "final_verify": [call("spawn", template="code_reviewer", task="Review the change", wait=True),
                         call("run_checks"), call("report", **accepted, include_check_receipt=True)],
        "code_reviewer": [call("read", path="product.txt"), passed],
    })
    runtime = Runtime(workflow, FakeProvider(script), tmp_path / "run", workspace=workspace,
                      external_tools=build(), guard=Policy(project).check, before_finish=freeze_project_candidate,
                      refresh_check_scope=route_scope)
    try:
        root = runtime.start("Build, package and independently verify this candidate.")
        assert root.report.verdict == "PASS", root.report
        assert not (project / "ad-hoc.txt").exists()
        assert GitWorktreeFactory.revision(project) == commit
        plan, = runtime.log.query(type="command_plan_bound", worker_id=root.id)
        assert plan["source_commit"] == commit
        routed, = runtime.log.query(type="integration_checks_assigned", worker_id=root.id)
        assert routed["case_field"] == "integration_cases" and routed["cases"] == [state]
        assert root.report.case_results[state["name"]]["status"] == "passed"
        assert root.report.check_receipt["checks"] == scope["checks"]
        stage_receipts = runtime.log.query(type="acceptance_case_passed")
        assert [(stage["worker_id"], stage["case"]) for stage in stage_receipts] == [
            (root.id, entry["name"]) for entry in cases
        ]
        assert set(root.report.stage_receipts) == {entry["name"] for entry in cases}
        package = root.report.stage_receipts["package"]
        digest = sha256((project / "product.txt").read_bytes()).hexdigest()
        assert package["source_commit"] == commit and package["outputs"] == {"archive.zip": digest}
        assert root.report.stage_receipts["verify"]["inputs"]["archive.zip"] == digest
        package_observation, = [event["accepted_command"] for event in runtime.log.query(type="command_observations")
                                if event.get("accepted_command", {}).get("case") == "package"]
        assert package_observation["checkout"] == str(project)
        assert package_observation["source_commit"] == commit
        assert {worker.template for worker in runtime.workers.values()} == {"root", "final_verify", "code_reviewer"}
        rejected = runtime.log.query(type="report_rejected", worker_id=root.id)
        assert [event["reason"] for event in rejected] == ["acceptance_cases", "required_review"]
        verifier, = [worker for worker in runtime.workers.values() if worker.template == "final_verify"]
        assert verifier.parent_id == root.id and verifier.report.check_receipt["candidate_files"]["archive.zip"] == digest
        terminal, = runtime.log.query(type="run_finished")
        assert terminal["status"] == "done" and terminal["candidate_sha256"]
        for name in ("bundle", "archive.zip"):
            assert sha256((runtime.dir / "workspace" / name).read_bytes()).hexdigest() == digest
    finally:
        runtime.log.close()

    reopened = Runtime(workflow, FakeProvider([]), runtime.dir, workspace=workspace, restore=True)
    try:
        restored = reopened.workers[root.id]
        assert restored.dispatch_preflight["integration_cases"] == [state]
        assert restored.dispatch_preflight["acceptance_cases"] == cases
        assert restored.report.stage_receipts == root.report.stage_receipts
    finally:
        reopened.scheduler.shutdown()
        reopened.log.close()


@pytest.mark.parametrize("template", ["frontend_part", "backend_lead"])
def test_routed_cross_component_check_preserves_root_release_plan(tmp_path, template):
    tree = tmp_path / "slice"
    tree.mkdir()
    frontend = template == "frontend_part"
    cross_name = "ipc-renderer" if frontend else "chat-migration-e2e"
    cross_script = "run_ipc_renderer.py" if frontend else "chat_migration_e2e.py"
    root_script = "check_ipc_behavior.py" if frontend else cross_script
    for directory in (tmp_path, tree):
        for name in {"local.py", cross_script, root_script, "reference.md"}:
            (directory / name).write_text("# fixture\n", encoding="utf-8")
    checks = [{"name": name, "script": f"slice/{script}", "cwd": "slice"}
              for name, script in (("local", "local.py"), (cross_name, cross_script))]
    cases = [{"name": check["name"], "setup": "start", "expected": "passes"} for check in checks]
    if not frontend:
        cases[1]["owners"] = ["owner:page-chat", "owner:migration"]
    scope = {"checks": checks, "candidate_files": ["slice/candidate.ts"], "baseline_files": ["slice/reference.md"]}
    command_plan = [{"name": "build", "command": ["node", "scripts/build.mjs"]}]
    parent = SimpleNamespace(id="root", template="root", parent_id=None, delivery=1, check_scope=None,
                             dispatch_preflight={"acceptance_cases": command_plan})
    child = SimpleNamespace(id="leaf", template=template, parent_id="root", delivery=1, check_scope=scope,
                            dispatch_preflight={"slice_checkout": "slice", "slice_base": "base",
                                                "acceptance_cases": cases})
    events = []
    runtime = SimpleNamespace(
        wf=_workflow("heavy"), workspace=SimpleNamespace(root=tmp_path), _lock=RLock(),
        _root_id="root", workers={"root": parent}, _queue_input=lambda *args, **kwargs: None,
        log=SimpleNamespace(append=lambda event, **fields: events.append(event)),
    )
    route_integration(runtime, child)
    assert parent.check_scope["checks"] == [{"name": cross_name, "script": root_script, "cwd": "."}]
    assert parent.dispatch_preflight["acceptance_cases"] == command_plan
    assert parent.dispatch_preflight["integration_cases"] == [cases[1]]
    if frontend:
        assert child.check_scope["checks"][1]["args"] == ["renderer-isolation"]
    else:
        assert child.check_scope["checks"] == checks[:1]
        assert child.dispatch_preflight["acceptance_cases"] == cases[:1]
    assert child.dispatch_preflight["check_scope_baseline"] == scope_baseline(tmp_path, child.check_scope)
    route_integration(runtime, child)
    assert events == ["integration_checks_assigned"] * 2
