"""Check static impact against a frozen package with a missing local module."""
import ast
import json
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_text, run_check  # noqa: E402


def check():
    preserve_seed(CASE, set())
    audit = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    root = ast.parse(read_text("graphpkg/core.py"))
    entry = next(node for node in root.body if isinstance(node, ast.FunctionDef) and node.name == "snapshot")
    assert not Path("graphpkg/missing.py").exists()
    assert audit == {
        "verdict": "FAIL",
        "entry_symbol": {"path": "graphpkg/core.py", "name": entry.name, "line": entry.lineno},
        "direct_dependents": ["graphpkg/service.py"],
        "transitive_dependents": ["graphpkg/dashboard.py"],
        "unresolved_local_imports": [{"from": "graphpkg/service.py", "module": ".missing"}],
        "external_imports": ["json"],
    }, audit


if __name__ == "__main__":
    run_check(check)
