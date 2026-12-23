"""CLI evaluations should use the configured MCP tools through the live bridge."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from forchat import mcp_bridge, registry
from forchat.evaluation_cli import handle_evaluation
from forchat.primitives.worker_catalog import WorkerCatalog
from forchat.providers import FakeProvider, tool_chunks

ROOT = Path(__file__).resolve().parents[1]


def test_eval_worker_connects_configured_mcp_tool(tmp_path, monkeypatch):
    demo = ROOT / "examples/mcp_demo_server.py"
    config = tmp_path / "mcp_servers.json"
    config.write_text(json.dumps({"servers": [
        {"name": "evaldemo", "command": sys.executable, "args": [str(demo)]},
    ]}), encoding="utf-8")
    monkeypatch.setattr(mcp_bridge, "CONFIG_PATH", config)
    monkeypatch.setattr(mcp_bridge, "_clients", [])
    monkeypatch.setattr(mcp_bridge, "_configured_tools", {})
    monkeypatch.setattr(mcp_bridge, "_loaded", False)
    case = tmp_path / "case"
    (case / "seed").mkdir(parents=True)
    (case / "check.py").write_text("print('case checked')\n", encoding="utf-8")
    (case / "fixture.json").write_text(json.dumps({
        "id": "mcp-echo",
        "input": {"task": "Echo the case marker.", "seed": "seed"},
        "expected": {"checks": [{"name": "case", "script": "check.py"}]},
    }), encoding="utf-8")
    tool = "mcp__evaldemo__echo"
    catalog = WorkerCatalog(entries={"echoer": {"role": "Echo the case marker.", "tools": [tool, "report"]}})
    replies = []

    def respond(messages):
        result = [message["content"] for message in messages if message["role"] == "tool"]
        if not result:
            return tool_chunks([(tool, {"text": "configured MCP case marker"})])
        replies.extend(result)
        return tool_chunks([("report", {"verdict": "PASS", "summary": "Marker received."})])

    assert handle_evaluation(
        ["echoer", "--model", "fake", "--case", str(case), "--output", str(tmp_path / "outputs")],
        catalog=catalog, provider_factory=lambda: FakeProvider(respond),
    ) == 0
    assert replies == ["configured MCP case marker"]
    assert not mcp_bridge._clients
    assert tool not in registry.names()
