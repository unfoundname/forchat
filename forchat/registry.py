"""工具注册表：一个装饰器 = 一份 JSON Schema + 一个可调用体。

对照单文件版 agent.py 里手写的 TOOLS：
- name / 参数类型从函数签名自动推导，schema 与实现永远同步；
- JSON 解析失败、参数不匹配统一在这里兜住，工具函数不必自己处理；
- 新增工具 = 新增一个文件，不用改这里的任何一行。
"""
from __future__ import annotations

import importlib
import inspect
import json
import pkgutil
import types
import typing
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Callable

from .tool_output import as_output

_PY_TO_JSON = {str: "string", int: "integer", float: "number", bool: "boolean"}


def _schema_for(hint: Any) -> dict:
    """把常见 Python 注解映射成 JSON Schema（含 list/dict/Optional）。"""
    if hint in _PY_TO_JSON:
        return {"type": _PY_TO_JSON[hint]}
    if hint in (dict, typing.Dict):
        return {"type": "object"}
    if hint is typing.Any:
        return {}
    origin = typing.get_origin(hint)
    args = typing.get_args(hint)
    if origin in (typing.Union, types.UnionType):
        non_none = [arg for arg in args if arg is not type(None)]
        if len(non_none) == 1:
            return _schema_for(non_none[0])
        return {"anyOf": [_schema_for(arg) for arg in non_none]}
    if origin in (list, typing.List):
        item = _schema_for(args[0]) if args else {}
        return {"type": "array", "items": item}
    if origin in (dict, typing.Dict):
        return {"type": "object"}
    if origin in (tuple, typing.Tuple):
        return {"type": "array"}
    return {"type": "string"}


def _build_parameters(func: Callable[..., Any], parameter_details: dict[str, str | dict]) -> dict:
    """函数签名 -> JSON Schema。支持基本类型、list/dict、Optional[...]。"""
    hints = typing.get_type_hints(func)
    sig = inspect.signature(func)
    properties: dict[str, dict] = {}
    required: list[str] = []

    for pname, param in sig.parameters.items():
        hint = hints.get(pname, str)
        optional = param.default is not inspect.Parameter.empty

        origin = typing.get_origin(hint)
        prop = None
        if origin in (typing.Union, types.UnionType):      # X | None
            non_none = [a for a in typing.get_args(hint) if a is not type(None)]
            optional = True
            if len(non_none) == 1:
                hint = non_none[0]
            else:
                prop = _schema_for(hint)
        if prop is None:
            prop = _schema_for(hint)
        detail = parameter_details.get(pname)
        if isinstance(detail, dict):
            prop.update(deepcopy(detail))
        elif detail is not None:
            prop["description"] = detail
        properties[pname] = prop
        if not optional:
            required.append(pname)

    return {"type": "object", "properties": properties, "required": required}


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    # 本地工具：用 **kwargs 调用；MCP 工具为 None
    func: Callable[..., Any] | None = None
    # 外部工具（MCP）：直接吃原始 arguments JSON 字符串，参数结构不受本地 schema 限制
    raw_caller: Callable[[str], str] | None = None
    workspace_paths: dict[str, str | None] = field(default_factory=dict)
    parallel_safe: bool = False

    def to_spec(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


REGISTRY: dict[str, Tool] = {}


def tool(name: str | None = None, *, description: str = "", params: dict[str, str | dict] | None = None,
         parallel_safe: bool = False):
    """注册工具。params 可补充参数说明或面向模型的 JSON Schema。"""

    def deco(func: Callable[..., Any]) -> Callable[..., Any]:
        tname = name or func.__name__
        REGISTRY[tname] = Tool(
            name=tname,
            description=description or inspect.getdoc(func) or "",
            parameters=_build_parameters(func, params or {}),
            func=func,
            parallel_safe=parallel_safe,
        )
        return func

    return deco


def register_external(
    name: str,
    description: str,
    parameters: dict,
    caller: Callable[[str], str],
    *,
    workspace_paths: dict[str, str | None] | None = None,
    parallel_safe: bool = False,
) -> None:
    """注册外部工具（MCP）：schema 由对端给出，执行走 caller(原始参数 JSON)。"""
    REGISTRY[name] = Tool(
        name=name,
        description=description,
        parameters=parameters,
        func=None,
        raw_caller=caller,
        workspace_paths=workspace_paths or {},
        parallel_safe=parallel_safe,
    )


def names() -> list[str]:
    return sorted(REGISTRY)


def unregister(name: str) -> bool:
    return REGISTRY.pop(name, None) is not None


def execute(name: str, arguments: str) -> str:
    """执行一次工具调用。任何异常都变成字符串回执，交给模型自己纠错。"""
    item = REGISTRY.get(name)
    if item is None:
        return f"错误：没有名为 {name} 的工具，可用：{', '.join(names())}"

    return execute_tool(item, arguments)


def execute_tool(item: Tool, arguments: str) -> str:
    """Run a global or turn-scoped tool with identical argument and error handling."""
    # 外部工具（MCP）：参数在对端校验，这里只负责把原始 JSON 递过去
    if item.raw_caller is not None:
        try:
            return as_output(item.raw_caller(arguments or "{}"))
        except Exception as exc:                     # noqa: BLE001
            return f"错误：{type(exc).__name__}: {exc}"

    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError as exc:
        return f"错误：参数不是合法 JSON（{exc}），请重新生成完整参数，不要截断"

    if not isinstance(args, dict):
        return "错误：参数必须是 JSON 对象"

    if item.func is None:
        return "错误：工具没有实现"
    try:
        return as_output(item.func(**args))
    except TypeError as exc:
        return f"错误：参数与工具定义不匹配（{exc}），请检查必填项"
    except Exception as exc:                     # noqa: BLE001
        return f"错误：{type(exc).__name__}: {exc}"


def load_tools(package: str = "forchat.tools") -> list[str]:
    """扫描包内所有模块并 import，让 @tool 装饰器自动完成注册。"""
    mod = importlib.import_module(package)
    loaded = []
    for info in pkgutil.iter_modules(mod.__path__):
        if info.name.startswith("_"):
            continue
        importlib.import_module(f"{package}.{info.name}")
        loaded.append(info.name)
    return loaded
