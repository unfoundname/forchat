"""MCP 桥：读配置 → 拉起服务端子进程 → 把它的工具注册进本地工具表。

暴露给模型的工具名带前缀 `mcp__<server>__<tool>`，避免和本地工具撞名，
也让模型（和日志）一眼看出这个工具是外来的。

应用数据目录下的 mcp_servers.json：
    {
      "servers": [
        {"name": "demo", "command": "python", "args": ["examples/mcp_demo_server.py"]}
      ]
    }

服务端可在工具元数据 forchat/workspacePaths 中声明工作区路径参数及默认值。
参数由桥接层绑定到执行它的 worker 工作区，路径护栏按同一声明检查。
"""
from __future__ import annotations

import json
from pathlib import Path

from . import registry
from .app_paths import app_data_dir
from .isolation import resolve_cwd
from .mcp import MCPClient, MCPTransportError

CONFIG_PATH: Path | None = None
_clients: list[MCPClient] = []
_configured_tools: dict[str, registry.Tool] = {}
_loaded = False


def register_server_tool(server: str, client: MCPClient, spec: dict) -> str:
    original = spec.get("name", "")
    exposed = f"mcp__{server}__{original}"[:64]
    description = spec.get("description") or f"{server} 提供的工具 {original}"
    parameters = spec.get("inputSchema") or {"type": "object", "properties": {}}
    metadata = spec.get("_meta")
    declared = metadata.get("forchat/workspacePaths") if isinstance(metadata, dict) else {}
    if not isinstance(declared, dict):
        declared = {}
    workspace_paths = {key: default for key, default in declared.items()
                       if parameters.get("properties", {}).get(key, {}).get("type") == "string"
                       and (default is None or isinstance(default, str))}

    def caller(raw: str, _client: MCPClient = client, _name: str = original) -> str:
        try:
            args = json.loads(raw or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError(f"参数不是合法 JSON（{exc}）") from exc
        if not isinstance(args, dict):
            raise ValueError("arguments 必须是 JSON 对象")
        for key, default in workspace_paths.items():
            value = args.get(key)
            if value is None or value == "":
                value = default
            if value is None:
                continue
            if not isinstance(value, str):
                raise ValueError(f"{key} 必须是路径字符串")
            path, problem = resolve_cwd(str(Path(value).expanduser()))
            if problem:
                raise ValueError(f"{key} 不在工作区：{problem}")
            args[key] = str(path)
        try:
            return _client.call_tool(_name, args)
        except MCPTransportError as exc:
            # 子进程崩了/超时：重启一次再试，失败就把异常交给 registry 变成错误回执
            _client.restart(exc)
            return _client.call_tool(_name, args)

    registry.register_external(exposed, description, parameters, caller, workspace_paths=workspace_paths)
    return exposed


def connect_from_config(config_path: Path | str | None = None, *, only: set[str] | None = None) -> list[MCPClient]:
    """连接配置里的所有 MCP 服务端。失败不影响本地工具，只打印警告。"""
    global _loaded
    if _loaded or only == set():
        return _clients
    _loaded = only is None

    configured = CONFIG_PATH if config_path is None else config_path
    path = Path(configured) if configured is not None else app_data_dir() / "mcp_servers.json"
    if configured is None and not path.is_file():
        path = Path("mcp_servers.json")
    if not path.is_file():
        return _clients

    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[mcp] 配置读取失败：{exc}")
        return _clients

    for entry in config.get("servers", []):
        name = entry.get("name") or "server"
        if (only is not None and name not in only) or any(client.name == name for client in _clients):
            continue
        if not entry.get("command"):
            print(f"[mcp] {name}: 缺少 command，跳过")
            continue
        client = None
        try:
            client = MCPClient(name, entry["command"], args=entry.get("args"), env=entry.get("env"),
                               cwd=entry.get("cwd"), timeout=float(entry.get("timeout", 20)))
            client.start()
            tools = client.list_tools()
        except Exception as exc:                    # noqa: BLE001
            if client is not None:
                client.close()
            print(f"[mcp] {name}: 连接失败 —— {exc}")
            continue

        registered = [register_server_tool(name, client, tool) for tool in tools]
        _configured_tools.update({name: registry.REGISTRY[name] for name in registered})
        _clients.append(client)
        info = client.server_info or {}
        print(
            f"[mcp] {name}: 已连接 {info.get('name', '?')} {info.get('version', '')}，"
            f"注册 {len(registered)} 个工具"
        )
        for tool_name in registered:
            print(f"[mcp]   - {tool_name}")

    return _clients


def close_all() -> None:
    global _loaded
    for client in _clients:
        client.close()
    _clients.clear()
    for name, tool in _configured_tools.items():
        if registry.REGISTRY.get(name) is tool:
            del registry.REGISTRY[name]
    _configured_tools.clear()
    _loaded = False
