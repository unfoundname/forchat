"""A scoped MCP adapter for ForChat's existing image operations."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _common import ok, serve

from forchat import registry
from forchat.isolation import visual_worktree_scope, workspace_scope
from forchat.model_actions import ACTIONS, VISUAL_MCP, action_call, action_spec
from forchat.policy import Policy

registry.load_tools()
OPERATIONS = {k: registry.REGISTRY[k].to_spec()["function"] for k in ACTIONS[VISUAL_MCP].values()}
SCHEMA = action_spec(VISUAL_MCP, OPERATIONS)["function"]
TOOLS = [{"name": "analyze", "description": SCHEMA["description"], "inputSchema": SCHEMA["parameters"]}]


def handle(name, args):
    if name != "analyze":
        raise ValueError("Unknown image operation")
    operation, params = action_call(VISUAL_MCP, args, OPERATIONS)
    root = Path(os.environ["FORCHAT_IMAGE_ROOT"]).resolve(strict=True)
    tree = os.environ["FORCHAT_IMAGE_TREE"]
    raw = json.dumps(params, ensure_ascii=False)
    if problem := Policy(root).check(operation, raw, [tree]):
        return ok("错误：" + problem, True)
    with workspace_scope(root), visual_worktree_scope(tree):
        result = registry.execute(operation, raw)
    return ok(result, result.startswith("错误"))


if __name__ == "__main__":
    raise SystemExit(serve("visual", "1.0.0", TOOLS, handle))
