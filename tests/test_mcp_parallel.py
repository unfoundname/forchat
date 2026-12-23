"""One code-graph server can serve unrelated Worker workspaces simultaneously."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from forchat import registry
from forchat.isolation import workspace_scope
from forchat.mcp import MCPClient
from forchat.mcp_bridge import register_server_tool


def test_concurrent_graph_calls_reconnect_without_crossing_workspaces(tmp_path):
    script = Path(__file__).resolve().parents[1] / "extensions" / "code_graph" / "mcp_server.py"
    client = MCPClient("parallel_graph", sys.executable, [str(script)]).start()
    lookup = next(tool for tool in client.list_tools() if tool["name"] == "find_symbol")
    name = register_server_tool("parallel_graph", client, lookup)
    try:
        folders = [tmp_path / f"worker_{i}" for i in range(12)]
        for folder in folders:
            folder.mkdir()
            (folder / "work.py").write_text(f"def {folder.name}(): pass\n", encoding="utf-8")

        def query(folder):
            with workspace_scope(folder):
                hits = json.loads(registry.execute(name, '{"name":"worker_"}'))["hits"]
            assert [(hit["name"], Path(hit["path"])) for hit in hits] == [(folder.name, folder / "work.py")]

        with ThreadPoolExecutor(max_workers=len(folders)) as pool:
            list(pool.map(query, folders))
            client.proc.kill()
            client.proc.wait(timeout=5)
            list(pool.map(query, folders))
    finally:
        client.close()
        registry.unregister(name)
