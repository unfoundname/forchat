"""PTC's public schema and the static gate shared by every Worker implementation."""

from __future__ import annotations

import ast
import operator

from .program_data import FUNCTIONS, KINDS, METHODS, NAMESPACES, ProgramError

MAX_SOURCE = 12_000
MAX_CALLS = 64

COMPARE = {
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda x, y: x in y,
    ast.NotIn: lambda x, y: x not in y,
}
OUTPUT_FUNCS = {"inspect", "print"}
_NODES = (
    ast.Module,
    ast.Await,
    ast.Try,
    ast.ExceptHandler,
    ast.DictComp,
    ast.Import,
    ast.alias,
    ast.Expr,
    ast.Assign,
    ast.AugAssign,
    ast.Pass,
    ast.While,
    ast.Break,
    ast.Continue,
    ast.GeneratorExp,
    ast.Set,
    ast.FunctionDef,
    ast.Return,
    ast.arguments,
    ast.arg,
    ast.For,
    ast.If,
    ast.Name,
    ast.Load,
    ast.Store,
    ast.Call,
    ast.Attribute,
    ast.keyword,
    ast.Constant,
    ast.List,
    ast.Tuple,
    ast.Dict,
    ast.Subscript,
    ast.Slice,
    ast.ListComp,
    ast.comprehension,
    ast.Compare,
    *COMPARE,
    ast.BoolOp,
    ast.And,
    ast.Or,
    ast.UnaryOp,
    ast.Not,
    ast.USub,
    ast.BinOp,
    ast.BitOr,
    ast.Add,
    ast.Mod,
    ast.Sub,
    ast.IfExp,
    ast.JoinedStr,
    ast.FormattedValue,
)


PROGRAM_SPEC: dict = {
    "type": "function",
    "function": {
        "name": "run_code",
        "description": "PTC：用受限 Python 批量查询再筛选。只把 inspect 输出交给模型。仅内置 json 与 re 数据处理，不支持加载其他模块、系统或目录操作。",
        "parameters": {
            "type": "object",
            "required": ["code"],
            "additionalProperties": False,
            "properties": {"code": {"type": "string", "maxLength": MAX_SOURCE}},
        },
    },
}


def program_spec(names):
    tools = "、".join(
        "tools." + name if name.isidentifier() and name != "call" else f'tools.call("{name}",...)'
        for name in names
    )
    example = (
        'texts=parallel([tools.read(path=p) for p in ["a.ts","b.ts"]])\n'
        'for text in texts: inspect([x for x in text.splitlines() if "export" in x][:20])'
    )
    description = (
        PROGRAM_SPEC["function"]["description"] + f" 本次可用：{tools}。"
        "工具用命名参数。结果可按文本处理或用 data(结果) 取结构化值。可用 for、if、def、列表和字典推导、切片、"
        "splitlines、strip、startswith、append、extend、len、zip、enumerate、next、loads、dumps。hasattr/getattr 仅限工具返回的公开 JSON 字段。"
        "单次最多64个实际查询，同一程序重复 read 看到同一份结果。用 type(value) 取类型名。"
        "不使用 open、os 或 subprocess，直接用已列出的 tools 方法。"
    )
    if "glob" in names:
        description += " glob 返回每行一个路径，data(结果)['paths'] 为路径数组。"
    if "read" in names:
        description += (
            " 读原文用 tools.read(path=p).text，其他字段有 start、end、total、complete。"
            "缺失路径返回 state=missing、complete=false、空 text 和 suggestions，勿当成已读。"
            "解析完整 JSON 用 loads(tools.read(path=p, limit=2000))。多文件查询示例：\n"
            + example
        )
    return {
        **PROGRAM_SPEC,
        "function": {**PROGRAM_SPEC["function"], "description": description},
    }


def is_query(node):
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "tools"
    )


def query_name(node):
    if node.func.attr != "call":
        return node.func.attr
    if not node.args or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
        raise ProgramError("tools.call 需要固定工具名")
    return node.args[0].value


class _DataSyntax(ast.NodeTransformer):
    """Normalize a few common spellings, then check every resulting node as usual."""

    def __init__(self, tree, allowed):
        self.aliases = {}
        self.shortcuts = set(allowed).intersection({"read", "glob", "grep"})
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                self.shortcuts.discard(node.name)
            if isinstance(node, ast.Import):
                for item in node.names:
                    if item.name == "glob" and not item.asname and "glob" in self.shortcuts:
                        # The interpreter never imports a Python module. Only
                        # the short spelling of the already granted tool exists.
                        item.name = "tools"
                    if item.name in NAMESPACES and item.asname:
                        if item.asname in {
                            "os",
                            "sys",
                            "tools",
                            "subprocess",
                            *NAMESPACES,
                            *FUNCTIONS,
                        } or item.asname.startswith("__"):
                            raise ProgramError("模块别名与保留标识冲突")
                        self.aliases[item.asname] = item.name
                        item.asname = None

    def visit_Attribute(self, node):
        if (
            node.attr == "__name__"
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "type"
        ):
            return self.visit(node.value)
        if isinstance(node.value, ast.Name) and node.value.id in self.aliases:
            node.value.id = self.aliases[node.value.id]
        return self.generic_visit(node)

    def visit_Compare(self, node):
        # Translate type(result) == dict to the interpreter's type-name comparison.
        # Do not bind class or function objects into the program's scope.
        if (
            isinstance(node.left, ast.Call)
            and isinstance(node.left.func, ast.Name)
            and node.left.func.id == "type"
            and len(node.ops) == 1
            and isinstance(node.comparators[0], ast.Name)
            and node.comparators[0].id in KINDS
        ):
            node.comparators[0] = ast.Constant(value=node.comparators[0].id)
            if isinstance(node.ops[0], (ast.Is, ast.IsNot)):
                node.ops[0] = ast.Eq() if isinstance(node.ops[0], ast.Is) else ast.NotEq()
        return self.generic_visit(node)

    def visit_Call(self, node):
        fn = node.func
        if isinstance(fn, ast.Name) and fn.id in self.shortcuts:
            node.func = ast.Attribute(value=ast.Name(id="tools", ctx=ast.Load()), attr=fn.id, ctx=ast.Load())
        elif isinstance(fn, ast.Attribute) and fn.attr == "__str__" and not node.args and not node.keywords:
            node.func = ast.Name(id="str", ctx=ast.Load())
            node.args = [fn.value]
        return self.generic_visit(node)


def check_program(tree, allowed):
    _DataSyntax(tree, allowed).visit(tree)
    functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    referenced = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    for index, node in enumerate(ast.walk(tree)):
        if isinstance(node, ast.Try):
            if node.orelse or node.finalbody or len(node.handlers) != 1:
                raise ProgramError("try 仅支持一个 except Exception 处理数据错误")
            exc = node.handlers[0]
            if (
                not isinstance(exc.type, ast.Name)
                or exc.type.id != "Exception"
                or exc.name
                and (exc.name.startswith("_") or exc.name == "tools")
            ):
                raise ProgramError("用 except Exception 处理数据错误")
        if isinstance(node, ast.Await) and not is_query(node.value):
            raise ProgramError("await 只能用于已授权的工具调用")
        if isinstance(node, ast.Import) and any(
            a.asname or (a.name not in {*NAMESPACES, "tools"} and a.name.partition(".")[0] in referenced)
            for a in node.names
        ):
            query = ("查路径用 tools.glob(pattern='*.txt')。" if "glob" in allowed else
                     "列目录用 tools.read(path='.')。" if "read" in allowed else "")
            modules = "、".join(a.name for a in node.names)
            raise ProgramError(f"不能导入 {modules}。这里是工具查询环境，仅支持 json、re 和本实例已授权的 tools。"
                               + query + "请删除无用导入。需要完整 Python 时用 bash 在工作区执行脚本。")
        if isinstance(node, ast.FunctionDef):
            args = node.args
            if (
                node not in tree.body
                or node.name.startswith("_")
                or node.name in {*FUNCTIONS, *OUTPUT_FUNCS, "parallel", "tools", "isinstance", "next"}
                or node.decorator_list
                or args.posonlyargs
                or args.kwonlyargs
                or args.vararg
                or args.kwarg
                or any(
                    not isinstance(value, ast.Constant) or type(value.value) not in (int, str, bool, type(None))
                    for value in args.defaults
                )
                or node.returns
                or any(a.annotation or a.arg.startswith("_") for a in args.args)
                or len({a.arg for a in args.args}) != len(args.args)
                or node.name in NAMESPACES
            ):
                raise ProgramError("请在程序顶层定义辅助函数，只支持普通参数和字面量默认值")
        if index > 3000 or not isinstance(node, _NODES):
            raise ProgramError(f"不支持的语法或程序过长：{type(node).__name__}")
        # A lone underscore is a normal local target in tuple unpacking.
        if isinstance(node, ast.Name) and node.id != "_" and node.id.startswith("_"):
            raise ProgramError("不允许私有名称")
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise ProgramError("不允许访问私有属性")
        if isinstance(node, ast.Call):
            fn = node.func
            if is_query(node):
                if query_name(node) not in allowed:
                    names = "、".join(sorted(allowed)) or "无"
                    raise ProgramError(f"当前程序无权调用 {query_name(node)}。run_code 只接受已授权的并行查询，"
                                       f"本次可用工具为 {names}。其他已提供的工具请在程序外单独调用。")
            elif isinstance(fn, ast.Attribute):
                namespace = fn.value.id if isinstance(fn.value, ast.Name) else None
                if fn.attr not in (NAMESPACES[namespace] if namespace in NAMESPACES else METHODS):
                    raise ProgramError(f"未开放的方法 {fn.attr}")
            elif not isinstance(fn, ast.Name) or fn.id not in {
                *FUNCTIONS,
                *OUTPUT_FUNCS,
                "parallel",
                "isinstance",
                "next",
                *functions,
            }:
                raise ProgramError("只能调用已列出的工具与数据处理函数")
            if any(k.arg is None for k in node.keywords) and not is_query(node):
                raise ProgramError("不支持动态展开参数")
