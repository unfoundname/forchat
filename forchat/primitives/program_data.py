"""Pure data operations for PTC. Never resolve arbitrary Python objects or attributes."""

from __future__ import annotations

import json
import operator
import re
from collections.abc import Callable

from ..text import read_page
from ..tool_output import ToolOutput

MAX_ITEMS = 8_192
MAX_TEXT = 1_000_000


class ProgramError(ValueError):
    """An invalid program or a deterministic resource boundary."""


def _offset(match, index, pos):
    if not isinstance(match, PatternMatch) or type(index) is not int or not 0 <= index < len(match):
        raise ProgramError("正则分组序号无效")
    return match.bounds[index][pos]


def _pattern_call(target, name, args):
    if not isinstance(target, CompiledPattern):
        raise ProgramError("仅可在受限正则上执行匹配")
    pattern, flags = target
    return namespace_call("re", name, [pattern, *args], fixed_flags=flags)


METHODS: dict[str, Callable] = {
    "union": set.union,
    "start": lambda match, index=0: _offset(match, index, 0),
    "end": lambda match, index=0: _offset(match, index, 1),
    "span": lambda match, index=0: (_offset(match,index,0),_offset(match,index,1)),
    "pop": list.pop,
    "index": lambda v, *args: str.index(v, *args) if isinstance(v, str) else list.index(v, *args),
    "replace": str.replace,
    "setdefault": dict.setdefault,
    "isupper": str.isupper,
    "group": lambda match, index=0: match[index] if isinstance(match, PatternMatch) else None,
    "islower": str.islower,
    "isdigit": str.isdigit,
    "isalnum": str.isalnum,
    "splitlines": str.splitlines,
    "split": str.split,
    "strip": str.strip,
    "lstrip": str.lstrip,
    "rstrip": str.rstrip,
    "lower": str.lower,
    "upper": str.upper,
    "startswith": str.startswith,
    "endswith": str.endswith,
    "find": str.find,
    "includes": operator.contains,
    "count": str.count,
    "join": str.join,
    "get": dict.get,
    "append": list.append,
    "extend": list.extend,
    "keys": dict.keys,
    "values": dict.values,
    "items": dict.items,
    "add": set.add,
    "update": set.update,
}


def _data(output):
    if not isinstance(output, ToolOutput):
        raise ProgramError("data 需要直接传入带结构化结果的工具返回值")
    value_size(output.value)
    return json.loads(json.dumps(output.value, ensure_ascii=False))


def _has_field(value, key):
    if not isinstance(key, str) or key.startswith("_"):
        raise ProgramError("仅能读取公开的结果字段")
    data = as_data(value)
    return type(data) is dict and key in data


def _field(value, key, *default):
    if len(default) > 1:
        raise ProgramError("最多提供一个默认值")
    if not _has_field(value,key) and default:
        return default[0]
    return result_field(value,key)


FUNCTIONS: dict[str, Callable] = {
    "hasattr": _has_field,
    "getattr": _field,
    "data": _data,
    "len": len,
    "type": lambda value: value_type(value),
    "set": set,
    "any": any,
    "all": all,
    "sum": sum,
    "list": list,
    "dict": dict,
    "str": str,
    "int": int,
    "bool": bool,
    "sorted": sorted,
    "min": min,
    "max": max,
    "enumerate": enumerate,
    "zip": zip,
    "range": range,
    "loads": json.loads,
    "dumps": json.dumps,
}

KINDS = {
    "str": str,
    "list": list,
    "dict": dict,
    "set": set,
    "int": int,
    "float": float,
    "bool": bool,
    "tuple": tuple,
}


def as_data(value):
    return value.value if isinstance(value, ToolOutput) else value


def value_type(value):
    datum = as_data(value)
    return next(
        (name for name, kind in KINDS.items() if type(datum) is kind), "NoneType" if datum is None else "tuple"
    )


def value_size(value, depth=0):
    """Count nested references as well as distinct values before materializing text."""
    if depth > 18:
        raise ProgramError("数据嵌套过深")
    if isinstance(value, str):
        return len(value) + 1
    if value is None or type(value) in (int, bool, float):
        if type(value) is int and value.bit_length() > 128:
            raise ProgramError("数值过大")
        return 8
    if not isinstance(value, (list, tuple, dict, set)) or len(value) > MAX_ITEMS:
        raise ProgramError("数据类型不支持或序列过长")
    size = 1
    for part in value.items() if isinstance(value, dict) else value:
        size += value_size(part, depth + 1)
        if size > MAX_TEXT:
            raise ProgramError("中间结果过长，请缩小范围")
    return size


def result_field(value, key):
    """Dot access is JSON projection, never a lookup on a Python object."""
    if not _has_field(value, key):
        raise ProgramError(f"工具结果没有字段 {key}，用 inspect(data(工具结果)) 查看实际返回值")
    return _data(value)[key] if isinstance(value, ToolOutput) else value[key]


def method(target, name, args):
    if isinstance(target, CompiledPattern) and name in NAMESPACES["re"] - {"compile"}:
        return _pattern_call(target, name, args)
    if isinstance(target, ToolOutput) and name in {"get", "keys", "values", "items"}:
        target = _data(target)
    if name in {"splitlines", "split"} and isinstance(target, str) and len(target) > 200_000:
        raise ProgramError("请分段处理文本")
    if name == "join" and args and isinstance(target, str) and len(target) * len(args[0]) > MAX_TEXT:
        raise ProgramError("拼接结果过大")
    if name in {"extend", "update"} and sum(len(arg) for arg in args) > MAX_ITEMS:
        raise ProgramError("列表内容过长")
    if name in {"startswith", "endswith"} and args and isinstance(args[0], list):
        args[0] = tuple(args[0])
    if name == "replace" and len(args) in (2, 3) and all(isinstance(s, str) for s in [target, *args[:2]]):
        count = target.count(args[0])
        if len(args) == 3 and isinstance(args[2], int) and args[2] >= 0:
            count = min(count, args[2])
        if len(target) + count * (len(args[1]) - len(args[0])) > MAX_TEXT:
            raise ProgramError("替换结果过长")
    result = METHODS[name](target, *args)
    if name in {"append", "extend", "add", "setdefault", "update"}:
        value_size(target)
    if name in {"keys", "values", "items"}:
        return list(result)
    return result


def _loads(text):
    if (
        isinstance(text, ToolOutput)
        and isinstance(text.value, dict)
        and "complete" in text.value
        and "text" in text.value
        and text.value.get("format") != "json"
    ):
        if not text.value["complete"]:
            raise ProgramError("JSON 读取不完整，请增大 read 的 limit 或分段读取完整数据再解析")
        return json.loads(text.value["text"])
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        if read_page(text):
            raise ProgramError("JSON 读取不完整，请增大 read 的 limit 或分段读取完整数据再解析")
        # A complete read() normally includes line numbers. Never skip page markers or broken rows.
        source = []
        for index, line in enumerate(text.splitlines(keepends=True), 1):
            prefix, marker, body = line.partition(" | ")
            if not marker or prefix.strip() != str(index):
                raise
            source.append(body)
        return json.loads("".join(source))


def function(name, args, options=None):
    if name == "loads" and len(args) == 1:
        return _loads(args[0])
    if name == "range":
        values = range(*args)
        if len(values) > MAX_ITEMS:
            raise ProgramError("range 太长")
        return list(values)
    if name in {"enumerate", "zip", "sorted", "set", "list", "dict"}:
        if any(isinstance(item, (list, tuple, dict, set, str)) and len(item) > MAX_ITEMS for item in args):
            raise ProgramError("序列过长")
        result = FUNCTIONS[name](*args)
        return list(result) if name in {"enumerate", "zip"} else result
    if name == "dumps":
        if len(args) != 1:
            raise ProgramError("dumps 需要一个值")
        options = options or {}
        indent = options.get("indent")
        ascii_only = options.get("ensure_ascii", False)
        if (
            set(options) - {"indent", "ensure_ascii"}
            or type(ascii_only) is not bool
            or indent is not None
            and (type(indent) is not int or not 0 <= indent <= 4)
        ):
            raise ProgramError("dumps 可用 ensure_ascii 布尔值和 0 到 4 的 indent")
        return json.dumps(
            args[0],
            ensure_ascii=ascii_only,
            indent=indent,
            allow_nan=False,
            default=lambda v: sorted(v, key=str),
        )
    return FUNCTIONS[name](*args)


class CompiledPattern(tuple):
    """Only a checked pattern string and flags; never expose the host engine."""


class PatternMatch(tuple):
    """Store matched text and offsets without retaining the searched input."""

    bounds: tuple[tuple[int, int], ...]

    def __new__(cls, match):
        data = super().__new__(cls, (match.group(0), *match.groups()))
        data.bounds = tuple(match.span(i) for i in range(len(data)))
        return data


NAMESPACES = {
    "json": {"loads", "dumps"},
    "re": {"compile", "match", "fullmatch", "search", "findall", "finditer", "sub", "split"},
}
for _method in NAMESPACES["re"] - {"compile","split"}:
    METHODS[_method] = lambda target, *args, name=_method: _pattern_call(target,name,args)
PATTERN_FLAGS = {"I": 2, "IGNORECASE": 2, "M": 8, "MULTILINE": 8, "S": 16, "DOTALL": 16}


def namespace_call(namespace, name, args, *, fixed_flags=None):
    if name not in NAMESPACES[namespace]:
        raise ProgramError("未开放的模块操作")
    if namespace == "json":
        return function(name, args)
    try:
        import regex
    except ImportError as exc:
        raise ProgramError("缺少带超时限制的正则引擎，请用字符串筛选") from exc
    if not args or not isinstance(args[0], str) or len(args[0]) > 512:
        raise ProgramError("正则表达式最长 512 字符")
    pattern = args[0]
    repeats = re.findall(r"\{(\d+)(?:,(\d*))?\}", pattern)
    if (
        len(repeats) > 2
        or any(len(x) > 3 or int(x or 0) > 100 for pair in repeats for x in pair)
        or re.search(r"\{,\d|\(\?(?:R|[0-9]|&|P>|\()|\(\*", pattern)
    ):
        raise ProgramError("不支持递归或过大的正则重复次数")
    argc = 1 if name == "compile" else 3 if name == "sub" else 2
    if len(args) not in (argc, argc + 1) or not isinstance(args[argc - 1], str):
        raise ProgramError("请核对匹配参数")
    text = args[argc - 1]
    if len(text) > MAX_TEXT:
        raise ProgramError("输入超过本次数据处理容量，请分段匹配")
    extra = args[argc] if len(args) > argc else 0
    if type(extra) is not int or extra < 0:
        raise ProgramError("正则选项应为非负整数")
    flags = 0 if name in {"sub", "split"} else extra
    if fixed_flags is not None:
        if name not in {"split","sub"} and len(args) > argc:
            raise ProgramError("已编译正则不再接收标志")
        flags = fixed_flags
    if flags & ~26:
        raise ProgramError("只支持 re.I、re.M、re.S 标志")
    try:
        compiled = regex.compile(pattern, flags=flags)
        if compiled.groups > 24:
            raise ProgramError("正则分组过多")
        if name == "compile":
            return CompiledPattern((pattern, flags))
        if name in {"match", "search", "fullmatch"}:
            match = {"match": compiled.match, "search": compiled.search, "fullmatch": compiled.fullmatch}[name](
                text, timeout=0.05
            )
            return PatternMatch(match) if match else None
        if name == "sub" and (not isinstance(args[1], str) or len(args[1]) > 512):
            raise ProgramError("替换文本过长")
        count = pos = volume = 0
        part: object
        output: list = []
        for m in compiled.finditer(text, timeout=0.05):
            if extra and name in {"sub", "split"} and count >= extra:
                break
            count += 1
            if name == "finditer":
                part = PatternMatch(m)
                output.append(part)
            elif name == "findall":
                part = m.groups("") if compiled.groups > 1 else (m.group(compiled.groups) or "")
                output.append(part)
            else:
                output.append(text[pos : m.start()])
                if name == "sub":
                    output.append(m.expand(args[1]))
                else:
                    output.extend(m.groups())
                part = output[-1]
                pos = m.end()
            volume += value_size(part)
            if len(output) > MAX_ITEMS or volume > MAX_TEXT:
                raise ProgramError("匹配结果过大")
        if name in {"findall", "finditer"}:
            return output
        output.append(text[pos:])
        return "".join(output) if name == "sub" else output
    except (TimeoutError, regex.error, OverflowError, RecursionError) as exc:
        raise ProgramError("正则超时或格式不受支持") from exc


def format_value(pattern, values):
    """Only bare, fixed-size conversions. No mapping expressions or dynamic widths."""
    if type(pattern) is int and type(values) is int:
        return pattern % values
    if not isinstance(pattern, str) or re.search(r"%(?![sdr%])", pattern.replace("%%", "")):
        raise ProgramError("文本格式只支持 %s、%d、%r 和 %%")
    if len(pattern) > 12000:
        raise ProgramError("格式字符串过长")
    return pattern % values
