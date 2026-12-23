"""Code graph MCP: symbols, imports and symbol search over local files."""
from __future__ import annotations

import ast
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

EXTENSIONS_ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(EXTENSIONS_ROOT), str(EXTENSIONS_ROOT.parent)]

from _common import ok, serve  # noqa: E402

from forchat.atomic_file import open_resolved_file  # noqa: E402
from forchat.policy import Policy  # noqa: E402
from forchat.project_input import excluded_input_name, ordinary_project_file  # noqa: E402
from forchat.source_imports import parse_python_imports  # noqa: E402
from forchat.workspace_scan import iter_files  # noqa: E402

TOOLS = [
    {"name": "symbols", "description": "列出 Python/JS/TS 文件的函数、类和导出符号",
     "_meta": {"forchat/workspacePaths": {"path": "."}},
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "文件或目录"},
         "limit": {"type": "integer", "description": "最多文件数，默认 50"}}}},
    {"name": "imports", "description": "列出 Python 文件 import 关系",
     "_meta": {"forchat/workspacePaths": {"path": "."}},
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "文件或目录"}}}},
    {"name": "find_symbol", "description": "按名称搜索函数/类/组件符号",
     "_meta": {"forchat/workspacePaths": {"path": "."}},
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string"}, "path": {"type": "string"}},
         "required": ["name"]}},
]

PYTHON = {".py", ".pyi"}
SOURCE = PYTHON | {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}


def _skip_directory(name: str) -> bool:
    return name.startswith(".") or name.casefold() == "release" or excluded_input_name(name)


def _sources(path: Path, limit: int, suffixes: set[str] = SOURCE) -> Iterator[tuple[Path, str]]:
    direct = path.is_file()
    base = path.parent if direct else path
    if path != path.resolve(strict=True):
        raise ValueError("请选择工作区内的普通文件或目录")
    problem = Policy(base).check("read", json.dumps({"path": str(path)}))
    if problem:
        raise ValueError(problem)
    candidates = [path] if direct else sorted(iter_files(base, max_bytes=None, skip_dir=_skip_directory))
    count = 0
    for item in candidates:
        if count >= limit:
            break
        relative = item.relative_to(base)
        if item.suffix.lower() not in suffixes or excluded_input_name(item.name) or item.name.startswith("."):
            continue
        try:
            # Revalidate after open: a concurrent checkout can replace a file or a parent.
            with open_resolved_file(lambda: ordinary_project_file(base, relative)) as (_, stream, _):
                text = stream.read().decode("utf-8", errors="replace")
        except (OSError, RuntimeError, ValueError):
            if direct:
                raise ValueError("无法读取工作区内的普通源文件") from None
            continue
        count += 1
        yield item, text


def _python_symbols(text: str) -> list[dict]:
    tree = ast.parse(text)
    rows: list[dict] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            rows.append({"name": node.name, "kind": type(node).__name__,
                         "line": getattr(node, "lineno", 0)})
    return rows


def _js_symbols(text: str) -> list[dict]:
    pattern = re.compile(r"(?:export\s+)?(?:async\s+)?(?:function|class)\s+([A-Za-z_$][\w$]*)|(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*", re.M)
    rows = []
    for match in pattern.finditer(text):
        name = match.group(1) or match.group(2)
        rows.append({"name": name, "kind": "js-symbol", "line": text[:match.start()].count("\n") + 1})
    return rows


def symbols(args: dict) -> str:
    root = Path(args.get("path") or ".").absolute()
    limit = int(args.get("limit") or 50)
    out = {}
    for path, text in _sources(root, limit):
        try:
            rows = _python_symbols(text) if path.suffix.lower() in PYTHON else _js_symbols(text)
        except (SyntaxError, OSError) as exc:
            rows = [{"error": str(exc)}]
        out[str(path)] = rows
    return json.dumps(out, ensure_ascii=False, indent=2)[:20000]


def imports(args: dict) -> str:
    root = Path(args.get("path") or ".").absolute()
    out = {}
    for path, text in _sources(root, 1000, PYTHON):
        try:
            references = parse_python_imports(text, str(path))
        except (SyntaxError, OSError):
            continue
        names = set()
        for reference in references:
            modules = (reference.module,) if reference.module else reference.names
            prefix = "." * reference.level
            names.update(prefix + module for module in modules if module != "*")
        out[str(path)] = sorted(names)
    return json.dumps(out, ensure_ascii=False, indent=2)[:20000]


def find_symbol(args: dict) -> str:
    name = str(args.get("name") or "")
    root = Path(args.get("path") or ".").absolute()
    hits = []
    for path, text in _sources(root, 1000):
        try:
            rows = _python_symbols(text) if path.suffix.lower() in PYTHON else _js_symbols(text)
        except (SyntaxError, OSError):
            continue
        for row in rows:
            if name.lower() in row["name"].lower():
                hits.append({**row, "path": str(path)})
    return json.dumps({"name": name, "hits": hits[:200]}, ensure_ascii=False, indent=2)


def handle(name: str, args: dict) -> dict:
    operations = {"symbols": symbols, "imports": imports, "find_symbol": find_symbol}
    if name not in operations:
        return ok(f"unknown tool: {name}", True)
    try:
        return ok(operations[name](args))
    except (ValueError, OSError, RuntimeError) as exc:
        return ok(str(exc), True)


if __name__ == "__main__":
    raise SystemExit(serve("code-graph", "0.1.0", TOOLS, handle))
