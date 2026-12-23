"""On-demand local image analysis. A server is private to its worker and worktree."""
import json
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from .model_actions import ACTIONS, VISUAL_MCP

_CLIENTS: ContextVar[dict | None] = ContextVar("visual_mcp", default=None)


@contextmanager
def visual_analysis_scope():
    clients: dict = {}
    token = _CLIENTS.set(clients)
    try:
        yield
    finally:
        _CLIENTS.reset(token)
        for client in clients.values():
            client.close()


def analyze_image(operation, raw):
    from .isolation import visual_worktree, workspace
    from .mcp import MCPClient

    clients = _CLIENTS.get()
    if clients is None:
        with visual_analysis_scope():
            return analyze_image(operation, raw)
    root = workspace().resolve()
    tree = visual_worktree() or root
    key = root, tree
    if key not in clients:
        install = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
        server = install / "extensions/visual/mcp_server.py"
        client = MCPClient("visual", "python", [str(server)], cwd=str(install), env={
            "FORCHAT_IMAGE_ROOT": str(root), "FORCHAT_IMAGE_TREE": tree.relative_to(root).as_posix(),
            "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
        })
        client.start()
        clients[key] = client
    action = next(k for k, op in ACTIONS[VISUAL_MCP].items() if op == operation)
    return clients[key].call_tool("analyze", {**json.loads(raw), "action": action})
