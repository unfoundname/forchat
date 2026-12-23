"""Exercise the bundled MCP against independent Worker checkouts and scope grants."""
import json
import os
import sys
from pathlib import Path

from forchat import registry
from forchat.isolation import workspace_scope
from forchat.mcp import MCPClient
from forchat.mcp_bridge import register_server_tool
from forchat.policy import Policy
from forchat.tool_bridge import build


def test_shared_graph_uses_callers_workspace_and_scope(tmp_path, monkeypatch):
    server = Path(__file__).resolve().parents[1] / "extensions/code_graph/mcp_server.py"
    monkeypatch.setattr(registry, "REGISTRY", registry.REGISTRY.copy())
    workspaces = [tmp_path / ".runs" / worker / "workspace" for worker in ("first", "second")]
    for root, symbol in zip(workspaces, ("FirstCheckout", "SecondCheckout")):
        package = root / "projects" / "example"
        package.mkdir(parents=True)
        (package / "main.py").write_text(f"from .core import lookup\nclass {symbol}: pass\n", encoding="utf-8")
    outside = tmp_path / "other" / "external.py"
    outside.parent.mkdir()
    outside.write_text("class OutsideOnly: pass\n", encoding="utf-8")
    project = workspaces[0] / "projects/example"
    sensitive = project / ".ssh" / "keys.py"
    sensitive.parent.mkdir()
    sensitive.write_text("class PrivateOnly: pass\n", encoding="utf-8")
    os.link(outside, project / "alias.py")
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(outside.parent), str(project / "linked"))
    else:
        (project / "linked").symlink_to(outside.parent, target_is_directory=True)

    client = MCPClient("graph", sys.executable, [str(server)], cwd=str(tmp_path)).start()
    try:
        names = {spec["name"]: register_server_tool("code_graph", client, spec) for spec in client.list_tools()}
        tools = build()
        for root, symbol in zip(workspaces, ("FirstCheckout", "SecondCheckout")):
            with workspace_scope(root):
                find = tools[names["find_symbol"]][1]
                args = json.dumps({"name": "Checkout"})
                assert [item["name"] for item in json.loads(find(args))["hits"]] == [symbol]
                assert json.loads(tools[names["imports"]][1]("{}")) == {
                    str(root / "projects/example/main.py"): [".core"],
                }
                assert list(json.loads(tools[names["symbols"]][1]("{}"))) == [str(root / "projects/example/main.py")]
                assert "OutsideOnly" not in find(json.dumps({"path": str(outside), "name": "Only"}))

        allowed = ["projects/example"]
        policy = Policy(workspaces[0])
        assert policy.check(names["symbols"], "{}", allowed)
        assert not policy.check(names["symbols"], '{"path":"projects/example"}', allowed)
        assert policy.check(names["symbols"], '{"path":"projects/example/linked/external.py"}', allowed)
        assert policy.check(names["symbols"], '{"path":"projects/example/.ssh/keys.py"}', allowed)
        with workspace_scope(workspaces[0]):
            for path in ("projects/example/alias.py", "projects/example/linked/external.py", "projects/example/.ssh/keys.py"):
                result = tools[names["symbols"]][1](json.dumps({"path": path}))
                assert "OutsideOnly" not in result and "PrivateOnly" not in result
                assert "报错" in result or "错误" in result
    finally:
        client.close()
