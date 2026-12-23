"""Read static Python import statements without executing project code."""
from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ImportReference:
    module: str
    line: int
    level: int = 0
    names: tuple[str, ...] = ()


def read_python_imports(path: Path | str) -> list[ImportReference]:
    source = Path(path)
    return parse_python_imports(source.read_text(encoding="utf-8", errors="replace"), str(source))


def parse_python_imports(text: str, filename: str) -> list[ImportReference]:
    tree = ast.parse(text, filename=filename)
    references = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            references.extend(ImportReference(alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            references.append(ImportReference(node.module or "", node.lineno, node.level,
                                              tuple(alias.name for alias in node.names)))
    return references
