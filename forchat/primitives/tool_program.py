"""Bounded interpreter for composing typed, read-only tools. No Python execution or host attributes."""

from __future__ import annotations

import ast
from time import monotonic

from ..text import read_page, read_page_marker
from ..tool_output import ToolOutput
from .program_data import (
    KINDS,
    MAX_ITEMS,
    MAX_TEXT,
    NAMESPACES,
    PATTERN_FLAGS,
    ProgramError,
    as_data,
    format_value,
    function,
    method,
    namespace_call,
    result_field,
    value_size,
)
from .program_syntax import (
    COMPARE,
    MAX_CALLS,
    MAX_SOURCE,
    OUTPUT_FUNCS,
    check_program,
    is_query,
    query_name,
)

MAX_OUTPUT = 64_000
MAX_STEPS = 500_000


class ToolProgram:
    def __init__(self, allowed, invoke, stopped):
        self.allowed = allowed
        self.invoke = invoke
        self.stopped = stopped
        self.env = {}
        self.helpers = {}
        self.pages = {}
        self.reused = self.cached_chars = self.line = 0
        self.read_cache = {}
        self.active = set()
        self.output = []
        self.steps = self.calls = self.emitted = self.volume = 0
        self.deadline = monotonic() + 90

    def run(self, code):
        if not isinstance(code, str) or not code.strip() or len(code) > MAX_SOURCE:
            raise ProgramError(f"code 需要 1–{MAX_SOURCE} 个字符")
        try:
            tree = ast.parse(code, mode="exec")
            check_program(tree, self.allowed)
            if self._statements(tree.body):
                raise ProgramError("break 和 continue 只能用于循环")
        except ProgramError as exc:
            if self.line:
                raise ProgramError(f"第 {self.line} 行：{exc}") from exc
            raise
        except (SyntaxError, ValueError, TypeError, LookupError, ArithmeticError, RuntimeError) as exc:
            line = getattr(exc, "lineno", None) or self.line
            raise ProgramError(f"第 {line or 1} 行，请核对程序语法或数据：{str(exc)[:240]}") from exc
        return "\n".join(self.output) or "未输出内容，用 inspect(value) 返回筛选后的结果。"

    def _tick(self):
        self.steps += 1
        if self.steps > MAX_STEPS or monotonic() > self.deadline:
            raise ProgramError("已达到程序执行上限，请缩小范围")
        if (self.steps == 1 or self.steps % 64 == 0) and self.stopped():
            raise ProgramError("Worker 已停止")

    def _bounded(self, value):
        size = value_size(value)
        self.volume += size
        if size > MAX_TEXT or self.volume > 48_000_000:
            raise ProgramError("程序处理数据过多，请分段读取")
        return value

    def _bind(self, target, value):
        if isinstance(target, ast.Name) and target.id != "tools":
            self.env[target.id] = value
        elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
            original = self._expr(target.value)
            key = self._expr(target.slice)
            if not isinstance(original, (dict, list)) or type(key) not in (str, int):
                raise ProgramError("下标赋值需要当前列表或字典")
            original[key] = value
            self._bounded(original)
        elif (
            isinstance(target, (ast.Tuple, ast.List))
            and isinstance(value, (list, tuple))
            and len(target.elts) == len(value)
        ):
            for k, item in zip(target.elts, value):
                self._bind(k, item)
        else:
            raise ProgramError("只能绑定变量或定长解包变量")

    def _statements(self, body):
        for node in body:
            self.line = node.lineno
            self._tick()
            if isinstance(node, ast.Assign):
                value = self._expr(node.value)
                for target in node.targets:
                    self._bind(target, value)
            elif isinstance(node, ast.Try):
                try:
                    signal = self._statements(node.body)
                except ProgramError:
                    raise
                except (ValueError, TypeError, LookupError, ArithmeticError) as exc:
                    handler = node.handlers[0]
                    if handler.name:
                        self.env[handler.name] = str(exc)[:240]
                    signal = self._statements(handler.body)
                if signal:
                    return signal
            elif isinstance(node, ast.Expr):
                self._expr(node.value)
            elif (
                isinstance(node, ast.AugAssign)
                and isinstance(node.target, ast.Name)
                and isinstance(node.op, (ast.Add, ast.Sub))
            ):
                left, right = self._expr(node.target), self._expr(node.value)
                self._bind(
                    node.target, self._bounded(left + right if isinstance(node.op, ast.Add) else left - right)
                )
            elif isinstance(node, ast.FunctionDef):
                self.helpers[node.name] = node
            elif isinstance(node, ast.Return):
                if not self.active:
                    raise ProgramError("return 只能用于辅助函数")
                return node
            elif isinstance(node, (ast.For, ast.While)) and not node.orelse:
                iterator = iter(self._expr(node.iter)) if isinstance(node, ast.For) else iter(())
                while True:
                    self._tick()
                    if isinstance(node, ast.While):
                        if not self._expr(node.test):
                            break
                    else:
                        try:
                            item = next(iterator)
                        except StopIteration:
                            break
                        self._bind(node.target, item)
                    signal = self._statements(node.body)
                    if isinstance(signal, ast.Return):
                        return signal
                    if signal == "break":
                        break
            elif isinstance(node, ast.If):
                signal = self._statements(node.body if self._expr(node.test) else node.orelse)
                if signal:
                    return signal
            elif isinstance(node, ast.Break):
                return "break"
            elif isinstance(node, ast.Continue):
                return "continue"
            elif not isinstance(node, (ast.Pass, ast.Import)):
                raise ProgramError("请使用局部变量、条件、有限循环或辅助函数")

    def _elements(self, nodes, index=0):
        if isinstance(nodes, (ast.Tuple, ast.List)):
            yield from nodes.elts
            return
        if not isinstance(nodes, (ast.GeneratorExp, ast.ListComp, ast.DictComp)) or len(nodes.generators) > 4:
            raise ProgramError("推导需要一至四层 for")
        gen = nodes.generators[index]
        for item in self._expr(gen.iter):
            self._tick()
            self._bind(gen.target, item)
            if not all(self._expr(test) for test in gen.ifs):
                continue
            if index + 1 < len(nodes.generators):
                yield from self._elements(nodes, index + 1)
            else:
                yield nodes if isinstance(nodes, ast.DictComp) else nodes.elt

    def _gather(self, nodes, read, limit=MAX_ITEMS, reduce=None):
        entries: list = []
        used = 0
        outer = self.env
        if not isinstance(nodes, (ast.List, ast.Tuple)):
            self.env = self.env.copy()
        try:
            for element in self._elements(nodes):
                self._tick()
                if len(entries) >= limit:
                    raise ProgramError("超出列表或工具调用上限")
                value = read(element)
                if reduce == "first":
                    return [value]
                if reduce:
                    if bool(value) == (reduce == "any"):
                        return bool(value)
                    continue
                used += value_size(value)
                if used > MAX_TEXT:
                    raise ProgramError("列表内容过长")
                entries.append(value)
            return (reduce == "all") if reduce in ("any", "all") else entries
        finally:
            self.env = outer

    def _request(self, node):
        if not is_query(node):
            raise ProgramError("parallel 只接受 tools.方法(...) 调用列表")
        positional = node.args[1:] if node.func.attr == "call" else node.args
        if positional:
            if len(positional) != 1 or node.keywords:
                raise ProgramError("工具使用命名参数或单个对象")
            args = self._expr(positional[0])
        else:
            args = self._keywords(node.keywords)
        if not isinstance(args, dict) or not all(isinstance(k, str) for k in args):
            raise ProgramError("工具参数必须是对象")
        return query_name(node), args

    def _keywords(self, keywords):
        fields: dict[str, object] = {}
        for k in keywords:
            value = self._expr(k.value)
            part = {k.arg: value} if k.arg is not None else value
            if not isinstance(part, dict) or not all(isinstance(key, str) for key in part):
                raise ProgramError("工具展开参数必须是字符串键的对象")
            if fields.keys() & part.keys():
                raise ProgramError("参数名称重复")
            fields.update(part)
        return self._bounded(fields)

    def _tools(self, calls):
        if self.stopped():
            raise ProgramError("Worker 已停止")
        keys = [
            tuple(sorted(params.items()))
            if name == "read" and all(type(v) in (str, int) for v in params.values())
            else None
            for name, params in calls
        ]
        pending = [c for c, key in zip(calls, keys) if key not in self.read_cache]
        if self.calls + len(pending) > MAX_CALLS:
            raise ProgramError(f"已调用 {self.calls} 次，最多 64 次。请先筛选文件名，分批查询。")
        self.calls += len(pending)
        received = iter(self.invoke(pending) if pending else ())
        values = []
        fresh = {}
        for (name, params), key in zip(calls, keys):
            if key in self.read_cache:
                self.reused += 1
                v = self.read_cache[key]
            else:
                v = next(received)
                if key and isinstance(v, str) and self.cached_chars + len(v) <= 4 * MAX_TEXT:
                    fresh[key] = v
                    self.cached_chars += len(v)
            values.append(v)
            if name == "read" and set(params) == {"path"} and (page := read_page(v)):
                total, start, end = page
                if start == 1 and 0 < end < total <= MAX_ITEMS:
                    self.pages[id(v)] = (v, params["path"], page)
        self.read_cache.update(fresh)
        return values

    def _complete_json(self, text):
        entry = self.pages.get(id(text))
        if not entry or entry[0] is not text:
            return text
        _, path, page = entry
        total, _, _ = page
        full = self._bounded(self._tools([("read", {"path": path, "limit": total})])[0])
        if read_page(full):
            raise ProgramError("文件仍不完整，请用 offset/limit 分段读取")
        if not full.startswith(text.removesuffix(read_page_marker(*page))):
            raise ProgramError("分页期间文件已变化，请重新读取")
        return full

    def _call(self, node):
        if is_query(node):
            return self._tools([self._request(node)])[0]
        fn = node.func
        if node.keywords:
            if isinstance(fn, ast.Name) and fn.id == "dict" and not node.args:
                return self._keywords(node.keywords)
            if (isinstance(fn, ast.Name) and fn.id == "dumps") or (
                isinstance(fn, ast.Attribute)
                and isinstance(fn.value, ast.Name)
                and fn.value.id == "json"
                and fn.attr == "dumps"
            ):
                return function(
                    "dumps",
                    [self._expr(arg) for arg in node.args],
                    {k.arg: self._expr(k.value) for k in node.keywords},
                )
            raise ProgramError("普通函数只接受位置参数")
        if (
            isinstance(fn, ast.Name)
            and fn.id in {"all", "any"}
            and len(node.args) == 1
            and isinstance(node.args[0], ast.GeneratorExp)
        ):
            return self._gather(node.args[0], self._expr, reduce=fn.id)
        if isinstance(fn, ast.Name) and fn.id == "next":
            if len(node.args) not in (1, 2) or not isinstance(node.args[0], ast.GeneratorExp):
                raise ProgramError("next 需要生成器表达式和可选的默认值")
            defaults = [self._expr(v) for v in node.args[1:]]
            first = self._gather(node.args[0], self._expr, reduce="first")
            if first or defaults:
                return (first or defaults)[0]
            raise ProgramError("next 没有找到匹配项，可提供默认值")
        if isinstance(fn, ast.Name) and fn.id == "parallel" and len(node.args) == 1:
            return self._tools(self._gather(node.args[0], self._request, MAX_CALLS - self.calls))
        if isinstance(fn, ast.Name) and fn.id == "isinstance":
            if len(node.args) != 2 or not isinstance(node.args[1], ast.Name) or node.args[1].id not in KINDS:
                raise ProgramError("isinstance 的第二项需要数据类型名")
            value = self._expr(node.args[0])
            kind = KINDS[node.args[1].id]
            return isinstance(value, kind) or isinstance(as_data(value), kind)
        args = [self._expr(arg) for arg in node.args]
        if len(args) == 1 and (
            (isinstance(fn, ast.Name) and fn.id == "loads")
            or (
                isinstance(fn, ast.Attribute)
                and isinstance(fn.value, ast.Name)
                and fn.value.id == "json"
                and fn.attr == "loads"
            )
        ):
            args[0] = self._complete_json(args[0])
        if isinstance(fn, ast.Attribute):
            if isinstance(fn.value, ast.Name) and fn.value.id in NAMESPACES:
                return namespace_call(fn.value.id, fn.attr, args)
            return method(self._expr(fn.value), fn.attr, args)
        if fn.id in self.helpers:
            helper = self.helpers[fn.id]
            missing = len(helper.args.args) - len(args)
            if fn.id in self.active or len(self.active) >= 8 or not 0 <= missing <= len(helper.args.defaults):
                raise ProgramError("请核对辅助函数的参数，不能递归调用")
            if missing:
                args.extend(self._expr(v) for v in helper.args.defaults[-missing:])
            outer, self.env = self.env, self.env.copy()
            self.active.add(fn.id)
            try:
                self.env.update({a.arg: v for a, v in zip(helper.args.args, args)})
                signal = self._statements(helper.body)
                if isinstance(signal, ast.Return):
                    return self._expr(signal.value) if signal.value else None
                if signal:
                    raise ProgramError("break 和 continue 只能用于循环")
                return None
            finally:
                self.env = outer
                self.active.remove(fn.id)
        if fn.id in OUTPUT_FUNCS:
            line = " ".join(x if isinstance(x, str) else function("dumps", [x]) for x in args)
            self.emitted += len(line) + 1
            if self.emitted > MAX_OUTPUT:
                raise ProgramError("输出过长，请先筛选再 inspect")
            self.output.append(line)
            return None
        return function(fn.id, args)

    def _expr(self, node):
        self._tick()
        value = self._value(node)
        if isinstance(node, ast.Name):
            # A lookup reuses a value, but its nested containers may have changed.
            if value_size(value) > MAX_TEXT:
                raise ProgramError("数据过长")
            return value
        return self._bounded(value)

    def _value(self, node):
        read = self._expr
        if isinstance(node, ast.Constant) and type(node.value) in (str, int, bool, type(None)):
            return node.value
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "re":
            return PATTERN_FLAGS[node.attr]
        if isinstance(node, ast.Attribute):
            return result_field(read(node.value), node.attr)
        if isinstance(node, ast.Name):
            return self.env[node.id]
        if isinstance(node, ast.Await):
            return self._call(node.value)
        if isinstance(node, ast.Call):
            return self._call(node)
        if isinstance(node, ast.Set):
            return set(read(item) for item in node.elts)
        if isinstance(node, (ast.Tuple, ast.List, ast.ListComp, ast.GeneratorExp)):
            gathered = self._gather(node, read)
            return tuple(gathered) if isinstance(node, ast.Tuple) else gathered
        if isinstance(node, ast.DictComp):
            return dict(self._gather(node, lambda entry: (read(entry.key), read(entry.value))))
        if isinstance(node, ast.Dict):
            return {read(k): read(v) for k, v in zip(node.keys, node.values)}
        if isinstance(node, ast.Subscript):
            source = read(node.value)
            s = node.slice
            if isinstance(s, ast.Slice):
                return source[slice(*(read(v) if v else None for v in (s.lower, s.upper, s.step)))]
            key = read(s)
            if isinstance(source, ToolOutput) and isinstance(key, str):
                return result_field(source, key)
            return source[key]
        if isinstance(node, ast.Compare):
            left = read(node.left)
            for op, right in zip(node.ops, node.comparators):
                value = read(right)
                if not COMPARE[type(op)](left, value):
                    return False
                left = value
            return True
        if isinstance(node, ast.IfExp):
            return read(node.body if read(node.test) else node.orelse)
        if isinstance(node, ast.BoolOp):
            for expr in node.values:
                value = read(expr)
                if bool(value) == isinstance(node.op, ast.Or):
                    break
            return value
        if isinstance(node, ast.UnaryOp):
            value = read(node.operand)
            return not value if isinstance(node.op, ast.Not) else -value
        if isinstance(node, ast.BinOp):
            left, right = read(node.left), read(node.right)
            if isinstance(node.op, ast.BitOr):
                if not isinstance(left, set) or not isinstance(right, set):
                    raise ProgramError("仅支持集合之间的并集")
                return method(left, "union", [right])
            if isinstance(node.op, ast.Mod):
                return format_value(left, right)
            return left + right if isinstance(node.op, ast.Add) else left - right
        if isinstance(node, ast.JoinedStr):
            return "".join(str(read(v)) for v in node.values)
        if isinstance(node, ast.FormattedValue) and node.format_spec is None and node.conversion == -1:
            return read(node.value)
        raise ProgramError(f"不支持表达式 {type(node).__name__}")
