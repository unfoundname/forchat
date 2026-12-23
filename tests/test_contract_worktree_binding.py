"""Contract checks use the same Git candidate as the Worker that verifies them."""
import json

import pytest
from test_project_worktree_delivery import git

from forchat.isolation import workspace_scope
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.types import WorkerInstance
from forchat.providers import FakeProvider
from forchat.tool_bridge import build
from forchat.workflows.slice_delivery import slice_binding
from forchat.worktree import GitWorktreeFactory


@pytest.fixture
def contract_candidate(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "project")
    project = workspace.root
    (project / "checks").mkdir()
    (project / "inputs").mkdir()
    script = "checks/shape.py"
    (project / script).write_text("raise AssertionError('old integration script')\n", encoding="utf-8")
    (project / "inputs/routes.txt").write_text("old", encoding="utf-8")
    git(project, "init", "-q")
    git(project, "add", "--", "checks", "inputs")
    git(project, "-c", "user.name=QA", "-c", "user.email=qa@example.invalid", "commit", "-qm", "integration")
    factory = GitWorktreeFactory(project, project / ".worktrees")
    worktree = ".worktrees/candidate"
    candidate = project / worktree
    factory.ensure_slice(candidate, project)
    (candidate / script).write_text(
        "from pathlib import Path\n"
        "assert Path('routes.txt').read_text(encoding='utf-8') == 'candidate'\n", encoding="utf-8")
    (candidate / "inputs/routes.txt").write_text("candidate", encoding="utf-8")
    git(candidate, "-c", "user.name=QA", "-c", "user.email=qa@example.invalid", "commit", "-qam", "candidate")

    external = build()
    definition = WorkflowDef.from_dict({
        "name": "verify-contract-worktree",
        "entry": "root",
        "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "Register a contract", "tools": ["write_contract", "report"]},
            "implementation": {"role": "Check the implementation", "implementation_worktree": True,
                               "tools": ["verify_contract", "report"], "require_contracts": True},
            "review": {"role": "Check the candidate", "tools": ["verify_contract", "report"],
                       "require_contracts": True},
        },
    }, base_dir=tmp_path, known_tools=set(external))
    runtime = Runtime(definition, FakeProvider([]), tmp_path / "run", workspace=workspace,
                      worktree_factory=factory, external_tools=external, guard=Policy(project).check)
    root = WorkerInstance(id="n001-root", template="root", task="Register the interface", status="running")
    runtime.workers[root.id] = root
    try:
        with workspace_scope(project):
            yield runtime, root, worktree, script
    finally:
        runtime.log.close()


def _call(runtime, worker, name, **arguments):
    return runtime._execute_tool(
        worker, runtime.wf.workers[worker.template],
        {"name": name, "arguments": json.dumps(arguments)}, [],
    )


@pytest.mark.parametrize("review", [False, True])
def test_verify_contract_and_report_use_assigned_worktree(contract_candidate, review):
    runtime, root, worktree, script = contract_candidate
    role = "review" if review else "implementation"
    binding = ({"tool_directory": worktree} if review else slice_binding(
        runtime, runtime.wf.workers[role], runtime.workspace.root, [worktree], {}, existing_only=True))
    worker = WorkerInstance(
        id=f"n002-{role}", template=role, task="Verify the candidate", parent_id=root.id,
        status="running", scope=[worktree], dispatch_preflight=binding,
    )
    runtime.workers[worker.id] = worker
    checks = [{"name": "shape", "script": script, "cwd": "inputs"}]
    assert _call(runtime, root, "write_contract", key="routes", content="Declared routes", checks=checks).startswith("契约")

    result = _call(runtime, worker, "verify_contract", key="routes")
    assert result.startswith("契约校验：PASS"), result
    result = _call(runtime, worker, "report", verdict="PASS", summary="Candidate checked")
    assert result == "report 已记录", result
    assert worker.check_receipt is None
    assert runtime.state["contracts"]["routes"]["checks"] == checks


@pytest.mark.parametrize("nested", [False, True])
def test_verify_contract_refuses_checks_outside_worker_checkout(contract_candidate, nested):
    runtime, root, worktree, _ = contract_candidate
    project = runtime.workspace.root
    other = f"{worktree}/.worktrees/other" if nested else ".worktrees/other"
    runtime.worktree_factory.ensure_slice(project / other, project)
    (project / other / "checks/foreign.py").write_text(
        "from pathlib import Path\nPath('unexpected.txt').touch()\n", encoding="utf-8",
    )
    worker = WorkerInstance(
        id="n002-review", template="review", task="Verify the candidate", parent_id=root.id, status="running",
        scope=[worktree], dispatch_preflight={"tool_directory": worktree},
    )
    runtime.workers[worker.id] = worker
    checks = [{"script": f"{other}/checks/foreign.py", "cwd": other}]
    assert _call(runtime, root, "write_contract", key="routes", content="Declared routes", checks=checks).startswith("契约")

    result = _call(runtime, worker, "verify_contract", key="routes")
    assert result.startswith("错误："), result
    assert not (project / other / "unexpected.txt").exists()


def test_verify_contract_checks_the_bound_script_against_worker_scope(contract_candidate):
    runtime, root, worktree, script = contract_candidate
    worker = WorkerInstance(
        id="n002-review", template="review", task="Verify the candidate", parent_id=root.id, status="running",
        scope=[f"{worktree}/inputs"], dispatch_preflight={"tool_directory": worktree},
    )
    runtime.workers[worker.id] = worker
    checks = [{"script": script, "cwd": "inputs"}]
    assert _call(runtime, root, "write_contract", key="routes", content="Declared routes", checks=checks).startswith("契约")

    result = _call(runtime, worker, "verify_contract", key="routes")
    assert "路径不在授权范围" in result, result
