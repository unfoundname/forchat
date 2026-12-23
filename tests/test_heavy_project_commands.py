"""Heavy diagnostics use the ordinary shell without creating acceptance receipts."""
import json

from forchat.heavy_node_commands import bind_heavy_commands, fingerprint
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.environment import ProjectIsolation
from forchat.providers import FakeProvider
from forchat.tool_bridge import build


def test_heavy_worker_can_run_unplanned_and_explicit_diagnostics(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "project")
    tree = workspace.root / "slice"
    tree.mkdir()
    version = ["node", "-p", "process.version"]
    spec = build()["bash"][0]
    calls = []

    def execute(raw):
        args = json.loads(raw)
        calls.append(args)
        if args.get("shell") is True:
            return "ordinary shell command"
        return f"$ {' '.join(args['command'])}\ncwd={tree}\nexit=0\nstdout:\nv22.15.0"

    tools = {"bash": (spec, execute)}
    workflow = WorkflowDef.from_dict({
        "name": "heavy", "entry": "environment", "limits": {"shared_workspace": True},
        "workers": {"environment": {"role": "Prepare environment", "tools": ["bash", "report"],
                                    "dispatch_acceptance": "commands", "command_scope": [version]}},
    }, tmp_path, known_tools=set(tools))
    runtime = Runtime(workflow, FakeProvider([]), tmp_path / "run", workspace=workspace,
                      external_tools=tools, isolation=ProjectIsolation(), guard=Policy(workspace.root).check)
    try:
        template = workflow.workers["environment"]
        case = {"name": "toolchain", "setup": "Run Node", "expected": "exit 0", "command": version,
                "inputs": ["slice/pnpm-lock.yaml"], "outputs": []}
        worker = runtime._create_worker("environment", "Prepare", None, 0, scope=["slice"],
                                        dispatch_preflight={"slice_checkout": "slice", "acceptance_cases": [case]})
        schema = next(item["function"]["parameters"]["properties"] for item in runtime._tool_specs(template, worker)
                      if item["function"]["name"] == "bash")

        def command(args):
            return runtime._execute_tool(worker, template, {"name": "bash", "arguments": json.dumps(args)}, [])

        assert schema["diagnostic"]["type"] == "boolean"
        assert "enum" not in schema["command"]
        assert command({"command": version}).startswith("未执行正式验收：前置文件尚未就绪")
        assert calls == []
        assert command({"command": '["node",'}).startswith("错误：参数数组格式有误")
        assert command({"command": '["node",1]'}).startswith("错误：command 应为")
        assert calls == []
        assert "v22.15.0" in command({"command": ["node", "-v"]})
        assert "v22.15.0" in command({"command": json.dumps(version), "diagnostic": True})
        assert calls[-1]["command"] == version
        assert "cwd" in calls[-1] and calls[-1]["cwd"] == "slice"
        assert "diagnostic" not in calls[-1]
        encoded_version = json.dumps(version)
        assert command({"command": encoded_version, "shell": True}) == "ordinary shell command"
        assert calls[-1]["command"] == encoded_version
        assert worker.acceptance_receipts == {}
        assert "策略拒绝" in command({"command": ["node", "-v"], "cwd": str(tmp_path.parent)})
        assert len(calls) == 3

        (tree / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
        assert "v22.15.0" in command({"command": version})
        assert worker.acceptance_receipts["toolchain"]["ok"]
        assert runtime.log.query(type="acceptance_case_passed", worker_id=worker.id)
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()


def test_registered_heavy_calls_keep_stage_receipts_with_v15_options(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "project")
    tree = workspace.root / ".worktrees" / "owner"
    tree.mkdir(parents=True)
    (tree / "package.json").write_text("{}", encoding="utf-8")
    (tree / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
    stamp = "node_modules/.forchat-runtime/inputs.sha256"
    (tree / stamp).parent.mkdir(parents=True)
    (tree / stamp).write_text(fingerprint((tree / "package.json").read_bytes(),
                                          (tree / "pnpm-lock.yaml").read_bytes()), encoding="ascii")
    (tree / stamp).with_name("node.exe").write_bytes(b"already prepared toolchain")
    install = ["pnpm", "install", "--offline", "--frozen-lockfile"]
    package = ["node", "scripts/package.mjs"]
    artifact = "release/setup.exe"
    calls = []

    def execute(raw):
        args = json.loads(raw)
        assert args["command"] == package
        (tree / artifact).parent.mkdir(exist_ok=True)
        (tree / artifact).write_bytes(b"fixture package")
        return f"$ {' '.join(args['command'])}\ncwd={tree}\nexit=0\nstdout:\nfixture"

    spec = build()["bash"][0]
    _, bound = bind_heavy_commands({"bash": (spec, execute)}, workspace.root, tmp_path / "run")["bash"]

    def observed(raw):
        calls.append(json.loads(raw))
        return bound(raw)

    tools = {"bash": (spec, observed)}
    workflow = WorkflowDef.from_dict({
        "name": "heavy", "entry": "environment", "limits": {"shared_workspace": True},
        "workers": {"environment": {"role": "Prepare environment", "tools": ["bash", "report"],
                                    "dispatch_acceptance": "commands"}},
    }, tmp_path, known_tools=set(tools))
    runtime = Runtime(workflow, FakeProvider([]), tmp_path / "run", workspace=workspace,
                      external_tools=tools, isolation=ProjectIsolation(), guard=Policy(workspace.root).check)
    try:
        template = workflow.workers["environment"]
        cwd = tree.relative_to(workspace.root).as_posix()
        cases = [
            {"name": "dependencies", "setup": "Install", "expected": "Exit 0", "command": install,
             "inputs": [f"{cwd}/package.json", f"{cwd}/pnpm-lock.yaml"], "outputs": [f"{cwd}/{stamp}"]},
            {"name": "package", "setup": "Package", "expected": "New installer", "command": package,
             "inputs": [f"{cwd}/package.json", f"{cwd}/{stamp}"], "outputs": [f"{cwd}/{artifact}"],
             "after": ["dependencies"], "timeout_seconds": 480},
        ]
        worker = runtime._create_worker("environment", "Prepare", None, 0, scope=[cwd],
                                        dispatch_preflight={"slice_checkout": cwd, "acceptance_cases": cases})

        def command(args):
            return runtime._execute_tool(worker, template, {"name": "bash", "arguments": json.dumps(args)}, [])

        assert command({"command": package, "timeout_seconds": 600}).startswith("未执行正式验收：等待前置签收")
        encoded_package = {"command": json.dumps(package), "cwd": ".", "timeout_seconds": 600,
                           "observe_outputs": [artifact]}
        assert command(encoded_package).startswith("未执行正式验收：等待前置签收")
        assert command({"command": install, "cwd": "..", "timeout_seconds": 600}).startswith("未执行正式验收")
        assert command({"command": install, "shell": True, "timeout_seconds": 600}).startswith("未执行正式验收")
        assert not calls

        assert "exit=0" in command({"command": install, "timeout_seconds": 600, "diagnostic": True})
        assert worker.acceptance_receipts == {}
        original_node = (tree / stamp).with_name("node.exe").stat()
        original_digest = (tree / stamp).read_bytes()
        assert "已复用本工作树的依赖环境" in command({"command": install, "timeout_seconds": 600})
        assert calls[-1]["timeout_seconds"] == 600
        assert worker.acceptance_receipts["dependencies"]["ok"]
        assert set(worker.acceptance_receipts["dependencies"]["outputs"]) == {f"{cwd}/{stamp}"}
        assert (tree / stamp).read_bytes() == original_digest
        assert (tree / stamp).with_name("node.exe").stat() == original_node

        assert "exit=0" in command({**encoded_package, "shell": False,
                                    "observe_outputs": [str(tmp_path / "not-a-declared-output")],
                                    "output_contains": "not-the-real-output"})
        assert calls[-1] == {"command": package, "cwd": cwd, "shell": False, "timeout_seconds": 480}
        assert set(worker.acceptance_receipts["package"]["outputs"]) == {f"{cwd}/{artifact}"}
        assert [event["case"] for event in runtime.log.query(type="acceptance_case_passed")] == [
            "dependencies", "package"]
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()
