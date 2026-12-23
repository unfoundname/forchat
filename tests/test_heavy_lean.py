"""Lean advertises exactly its explicit tools and executes the same runtime operations."""
import os
import subprocess

from forchat import subproc
from forchat.isolation import LocalDevelopment, ProjectIsolation, isolation_scope, workspace_scope
from forchat.policy import Policy
from forchat.primitives import Replay, Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build
from test_worker_workflow_contracts import ROOT, _workflow


_CODER_TOOLS = {"read", "bash", "edit", "write", "rename", "report"}
_GRAPH_TOOLS = {f"mcp__code_graph__{operation}" for operation in ("symbols", "imports", "find_symbol")}


def test_lean_keeps_default_dispatch_separate_from_codegraph():
    package = ROOT / "examples/workflows/heavy-lean"
    local_tools = {name for name in build() if not name.startswith("mcp__")}
    workflow = WorkflowDef.load(package / "workflow.json", known_tools=local_tools)
    frozen = workflow.to_dict()["workers"]
    assert all(frozen[name]["explicit_tools"] is True for name in ("root", "coder"))
    assert workflow.entry == "root"
    assert set(workflow.workers["root"].tools) == _CODER_TOOLS | {"spawn"}
    assert set(workflow.workers["coder"].tools) == _CODER_TOOLS
    assert set(workflow.workers["root"].can_spawn) == {"coder"}
    assert workflow.workers["root"].require_delegated_pass and workflow.workers["root"].min_children == 1
    assert not workflow.workers["coder"].can_spawn
    assert set(workflow.workers) == {"root", "coder"} and not workflow.parts

    team = WorkflowDef.load(package / "team.json", known_tools=local_tools)
    for template in team.workers.values():
        assert template.explicit_tools and "rename" in template.tools
        assert "update_worker_status" not in template.tools

    graph = WorkflowDef.load(package / "code-graph.json", known_tools=local_tools | _GRAPH_TOOLS)
    assert graph.entry == "code_grapher" and set(graph.workers) == {"code_grapher"}
    assert graph.workers[graph.entry].explicit_tools
    assert set(graph.workers[graph.entry].tools) == _GRAPH_TOOLS | {"read", "report"}


def test_lean_rename_updates_only_self_and_preserves_graph_identity(tmp_path):
    def call(tool, **args):
        return tool_chunks([(tool, args)])

    done = call("report", verdict="PASS", summary="Done.")
    replies = TemplateResponder({
        "root": [
            call("rename", name="  项目   主控  "),
            call("rename", name=" \t "),
            call("rename", name="x" * 61),
            call("spawn", template="coder", task="Check the task.", wait=True), done,
        ],
        "coder": [
            call("rename", name="通讯实现"),
            call("rename", name="冒名", worker_id="n001-root"),
            call("rename", name="更新动作", action="正在实现"), done,
        ],
    })
    workspace = RunWorkspace.at(tmp_path / "project")
    runtime = Runtime(_workflow("heavy-lean"), FakeProvider(replies), tmp_path / "run", workspace=workspace,
                      external_tools=build())
    try:
        root = runtime.start("Name both workers.")
        coder = runtime.workers["n002-coder"]
        assert coder.report.verdict == root.report.verdict == "PASS"
        names = {root.id: "项目 主控", coder.id: "通讯实现"}
        for worker in (root, coder):
            schemas = {spec["function"]["name"]: spec["function"]["parameters"]
                       for spec in runtime._tool_specs(runtime.wf.workers[worker.template], worker)}
            assert "update_worker_status" not in schemas
            rename = schemas["rename"]
            assert rename["required"] == ["name"] and set(rename["properties"]) == {"name"}
            assert rename["additionalProperties"] is False and rename["properties"]["name"]["type"] == "string"
            assert runtime.log.query(type="tool_call", worker_id=worker.id)[0]["tool"] == "rename"
            attempts = [event["result"] for event in runtime.log.query(type="tool_result", worker_id=worker.id)
                        if event["tool"] == "rename"]
            assert len(attempts) == 3 and not attempts[0].startswith("错误")
            assert all(result.startswith("错误") for result in attempts[1:])
        events = runtime.log.query(type="worker_status_updated")
        assert [(event["worker_id"], event["delivery"], event["name"]) for event in events] == [
            (root.id, 1, names[root.id]), (coder.id, 1, names[coder.id]),
        ]
        assert all(event["action"] is None for event in events)
        graph = Replay(runtime.log).graph()
        nodes = {node["id"]: (node["name"], node["template"], node["parent"], node["task"])
                 for node in graph["nodes"]}
        assert nodes == {
            root.id: (names[root.id], "root", None, "Name both workers."),
            coder.id: (names[coder.id], "coder", root.id, "Check the task."),
        }
        assert graph["edges"] == [{"from": root.id, "to": coder.id}]
        assert all(not node["action"] for node in graph["nodes"])
    finally:
        runtime.log.close()


def test_lean_reports_project_bash_initialization_error(tmp_path, monkeypatch):
    launches = []

    def denied(argv, **kwargs):
        launches.append(argv)
        return subprocess.CompletedProcess(argv, 1, "", "NtCreateDirectoryObject(msys-2.0S5): 0xC0000022")

    monkeypatch.setattr(subproc, "run", denied)
    _, bash = build()["bash"]
    with workspace_scope(tmp_path), isolation_scope(ProjectIsolation()):
        result = bash('{"command":"printf READY"}')

    assert len(launches) == 1
    assert "exit=1" in result and "0xC0000022" in result
    assert "命令正文未执行" in result


def test_lean_root_and_coder_share_the_terminal_schema_and_file_tools(tmp_path):
    def call(tool, **args):
        return tool_chunks([(tool, args)])

    done = call("report", verdict="PASS", summary="Confirmed terminal and file edits.")
    replies = TemplateResponder({
        "root": [
            call("git", args=["status"]),
            call("update_worker_status", name="Lean fixture", action="Should be rejected"),
            call("write", path="seed.txt", content="root handoff\n"),
            call("spawn", template="coder", task="Use seed.txt to create delivery.txt.", wait=True),
            call("send_worker", worker_id="n002-coder", message="Should be rejected"),
            call("read", path="delivery.txt"), done,
        ],
        "coder": [
            call("read", path="seed.txt"),
            call("run_command", command="printf rejected > unapproved.txt"),
            call("spawn", template="coder", task="Should be rejected"),
            call("write", path="delivery.txt", content="draft\n"),
            call("edit", path="delivery.txt", old_string="draft", new_string="implemented"),
            call("bash", command=("$env:LEAN_MARK='kept'; Add-Content delivery.txt 'bash verified'"
                                  if os.name=="nt" else "printf 'bash verified\\n' >> delivery.txt")),
            call("bash", command=["python","-c",
                "import os;print(os.environ['LEAN_MARK'] if os.name=='nt' else 'kept')"]),
            done,
        ],
    })

    class ToolProvider(FakeProvider):
        def stream(self, model, messages, tools=None):
            specs = {spec["function"]["name"]: spec["function"]["parameters"] for spec in tools or []}
            role = "root" if "模板 root" in messages[0]["content"] else "coder"
            assert set(specs) == _CODER_TOOLS | {"compress"} | ({"dispatch"} if role == "root" else set())
            assert {v["type"] for v in specs["bash"]["properties"]["command"]["anyOf"]} == {"string","array"}
            assert "expected_exit" in specs["bash"]["properties"]
            return super().stream(model, messages, tools)

    workspace = RunWorkspace.at(tmp_path / "project")
    runtime = Runtime(_workflow("heavy-lean"), ToolProvider(replies), tmp_path / "run", workspace=workspace,
                      external_tools=build(), guard=Policy(workspace.root).check, isolation=LocalDevelopment())
    try:
        root = runtime.start("Coordinate one Lean coder using four local tools.")
        coder = runtime.workers["n002-coder"]
        assert coder.report.verdict == root.report.verdict == "PASS"
        assert (workspace.root / "delivery.txt").read_text(encoding="utf-8") == "implemented\nbash verified\n"
        assert not (workspace.root / "unapproved.txt").exists()
        blocked = runtime.log.query(type="tool_rejected")
        assert {(event["worker_id"], event["tool"]) for event in blocked} == {
            (root.id, "git"), (root.id, "update_worker_status"), (root.id, "send_worker"),
            (coder.id, "spawn"), (coder.id, "run_command"),
        }
        ran, direct = [event for event in runtime.log.query(type="tool_result", worker_id=coder.id) if event["tool"] == "bash"]
        assert ran["passed"] and direct["passed"] and "kept" in direct["result"].partition("stdout:")[2]
        terminal, = runtime.log.query(type="run_finished")
        assert terminal["status"] == "done" and terminal["workers"] == 2
    finally:
        runtime.log.close()
