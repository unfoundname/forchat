"""Manifest v2 process-plugin runtime self-check."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat import registry
from forchat.plugin_runtime import PluginRuntime


def _plugin(root: Path) -> Path:
    folder = root / "demo"
    folder.mkdir(parents=True)
    (folder / "plugin.json").write_text(json.dumps({
        "manifest_version": "2",
        "id": "demo",
        "name": "Demo Plugin",
        "version": "1.0.0",
        "api_version": "2",
        "runtime": "process",
        "entry": "plugin.py",
        "capabilities": ["tools"],
        "permissions": ["process"],
    }), encoding="utf-8")
    (folder / "plugin.py").write_text(
        "def register(ctx):\n"
        "    @ctx.tool('echo', description='echo text',\n"
        "              parameters={'type': 'object', 'properties': {'text': {'type': 'string'}},\n"
        "                          'required': ['text']})\n"
        "    def echo(text):\n"
        "        return text\n",
        encoding="utf-8",
    )
    return folder


def test_process_plugin_registers_and_runs_tool() -> None:
    root = tmpdir() / "plugins"
    _plugin(root)
    runtime = PluginRuntime(root)
    try:
        runtime.ensure_started()
        name = "demo.echo"
        assert name in registry.REGISTRY
        assert registry.execute(name, '{"text": "hello"}') == "hello"
        assert runtime.errors == {}
        assert runtime.stop_plugin("demo") is True
        assert name not in registry.REGISTRY
        runtime.start_by_id("demo")
        assert registry.execute(name, '{"text": "again"}') == "again"
    finally:
        runtime.close()
        registry.REGISTRY.pop("demo.echo", None)


def test_permission_gate() -> None:
    root = tmpdir() / "plugins"
    folder = root / "gated"
    folder.mkdir(parents=True)
    (folder / "plugin.json").write_text(json.dumps({
        "manifest_version": "2",
        "id": "gated",
        "name": "Gated",
        "version": "1.0.0",
        "api_version": "2",
        "runtime": "process",
        "entry": "plugin.py",
        "capabilities": ["tools"],
        "permissions": ["network"],
    }), encoding="utf-8")
    (folder / "plugin.py").write_text(
        "def register(ctx):\n"
        "    @ctx.tool('ping', description='ping')\n"
        "    def ping():\n"
        "        return 'pong'\n",
        encoding="utf-8",
    )
    denied = PluginRuntime(root)
    try:
        denied.ensure_started()
        assert "gated" in denied.errors, denied.errors
        assert "gated.ping" not in registry.REGISTRY
    finally:
        denied.close()
    policy = PluginRuntime(root, grants={"network"}, allowed={"process"})
    try:
        policy.ensure_started()
        assert "gated" in policy.errors, policy.errors
    finally:
        policy.close()
    allowed = PluginRuntime(root, grants={"network"})
    try:
        allowed.ensure_started()
        result = registry.execute("gated.ping", "{}")
        assert result == "pong", (result, allowed.errors)
    finally:
        allowed.close()
        registry.REGISTRY.pop("gated.ping", None)

    unsupported = tmpdir() / "plugins2"
    folder = unsupported / "screen"
    folder.mkdir(parents=True)
    manifest = json.loads((root / "gated" / "plugin.json").read_text(encoding="utf-8"))
    manifest["id"] = "screen"
    manifest["permissions"] = ["screen"]
    (folder / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "plugin.py").write_text("def register(ctx):\n    pass\n", encoding="utf-8")
    denied = PluginRuntime(unsupported, grants={"screen"})
    try:
        denied.ensure_started()
        assert "screen" in denied.errors, denied.errors
    finally:
        denied.close()


def test_grant_before_start() -> None:
    root = tmpdir() / "plugins"
    _plugin(root)
    runtime = PluginRuntime(root, grants=set())
    try:
        runtime.ensure_started()
        assert "demo" not in runtime.hosts
        host = runtime.grant_plugin("demo", {"process"})
        assert host is not None
        assert runtime.start_by_id("demo") is not None
        assert registry.execute("demo.echo", '{"text": "granted"}') == "granted"
    finally:
        runtime.close()
        registry.REGISTRY.pop("demo.echo", None)


def test_revoke_permission() -> None:
    root = tmpdir() / "plugins"
    _plugin(root)
    runtime = PluginRuntime(root, grants={"process"})
    try:
        runtime.ensure_started()
        assert runtime.revoke_plugin("demo", {"process"}) is not None
        try:
            runtime.start_by_id("demo")
        except PermissionError:
            pass
        else:
            raise AssertionError("revoked permission must block start")
    finally:
        runtime.close()
        registry.REGISTRY.pop("demo.echo", None)


def main() -> int:
    return run("插件运行时 v2 自检", [
        ("进程插件注册工具", test_process_plugin_registers_and_runs_tool),
        ("manifest 权限门禁", test_permission_gate),
        ("grant before start", test_grant_before_start),
        ("revoke permission", test_revoke_permission),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
