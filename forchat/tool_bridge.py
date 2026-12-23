"""能力工具 → 原语层的唯一桥接。

为什么要有这一层：原语层（primitives）不许 import 工具实现或 registry（依赖只能向下）。
它只接受一种朴素结构：

    { "read": (openai_tool_spec, caller(raw_arguments_json) -> str), ... }

所以"工具"只有一个来源（registry），"执行"只有一个实现（registry.execute），
这里只做形状转换，没有任何业务。
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from typing import Callable, TypeVar

from forchat import registry

from .tool_aliases import TOOL_ALIASES, with_tool_aliases

# name -> (OpenAI tool spec, 执行函数：吃原始参数 JSON，返回字符串回执)
ExternalTools = dict[str, tuple[dict, Callable[[str], str]]]
_T = TypeVar("_T")


def bind_tool_context(name: str, context: ContextVar[_T], value: _T) -> ExternalTools:
    """Supply trusted turn context inside the worker thread that invokes the tool."""
    def invoke(arguments: str) -> str:
        token = context.set(value)
        try:
            return registry.execute(name, arguments)
        finally:
            context.reset(token)

    invoke.context_bound = True
    return {name: (registry.REGISTRY[name].to_spec(), invoke)}


def build() -> ExternalTools:
    """把当前 registry 里的能力工具（本地 + 插件 + MCP）全部导出。"""
    from forchat import tools as _tools  # noqa: F401 - ensure local tools are registered

    from .plugin_runtime import ensure_started
    from .plugins import load_plugins

    load_plugins()
    ensure_started()
    tools: ExternalTools = {}
    for name, item in sorted(registry.REGISTRY.copy().items()):
        def caller(raw: str, _name: str = name, _item=item) -> str:
            from .worker_browser import active_browser
            if session := active_browser():
                from .tools._browser_actions import use_page
                return use_page(session, _name, raw)
            return registry.execute_tool(_item, raw)

        caller.parallel_safe = item.parallel_safe
        tools[name] = (item.to_spec(), caller)
    for name, target in TOOL_ALIASES.items():
        if target in tools and name not in tools:
            tools[name] = _tool_alias(name, target, tools[target])
    return tools


def _tool_alias(name, target, tool):
    original, invoke = tool
    spec = deepcopy(original)
    function = spec["function"]
    function["name"] = name
    return spec, invoke


@contextmanager
def cli_tools(*, mcp_servers: set[str] | None = None) -> Iterator[ExternalTools]:
    """Connect the requested MCP servers for this standalone process."""
    from .mcp_bridge import close_all, connect_from_config

    try:
        connect_from_config(only=mcp_servers)
        yield build()
    finally:
        close_all()


def known_names() -> set[str]:
    """workflow 校验时需要的"这台机器上现在有哪些能力工具"（含插件）。"""
    from forchat import tools as _tools  # noqa: F401 - ensure local tools are registered

    from .plugin_runtime import ensure_started
    from .plugins import load_plugins

    load_plugins()
    ensure_started()
    return with_tool_aliases(set(registry.names()))


def build_skill_loader() -> Callable[[str], str | None]:
    """技能正文加载器：原语层只拿到 name -> body 的函数，不认识 SKILL.md 格式。"""

    def load(name: str) -> str | None:
        from .skills import load_skills

        skill = load_skills().get(name)
        return skill.body if skill else None

    return load
