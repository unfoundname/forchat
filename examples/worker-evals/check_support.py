"""Small trusted checks shared by the worker evaluation cases."""
from __future__ import annotations

import json
import re
from pathlib import Path


def workspace_path(relative: str) -> Path:
    root = Path.cwd().resolve()
    target = (root / relative).resolve()
    assert target.is_relative_to(root), f"path leaves workspace: {relative}"
    assert target.is_file(), f"missing file: {relative}"
    return target


def read_text(relative: str) -> str:
    return workspace_path(relative).read_text(encoding="utf-8")


def read_json(relative: str):
    return json.loads(read_text(relative))


def preserve_seed(case_dir: Path, writable: set[str]) -> None:
    """Check protected inputs and reject unrelated output files."""
    expected = set(writable)
    for source in (case_dir / "seed").rglob("*"):
        if not source.is_file():
            continue
        relative = source.relative_to(case_dir / "seed").as_posix()
        expected.add(relative)
        if relative not in writable:
            assert workspace_path(relative).read_bytes() == source.read_bytes(), (
                f"protected file changed: {relative}"
            )
    for target in Path.cwd().rglob("*"):
        if target.is_file() and ".forchat-backups" not in target.relative_to(Path.cwd()).parts:
            relative = target.relative_to(Path.cwd()).as_posix()
            assert relative in expected, f"unexpected output file: {relative}"


def check_reference_outputs(case_dir: Path) -> None:
    writes = json.loads((case_dir / "reference.json").read_text(encoding="utf-8"))["writes"]
    preserve_seed(case_dir, set(writes))
    for path, content in writes.items():
        assert read_json(path) == json.loads(content), path


def css_rules(text: str) -> dict[str, dict[str, str]]:
    """Parse the flat, comment-tolerant CSS subset used by these fixtures."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    block = re.compile(r"([^{}]+)\{([^{}]*)\}")
    assert not block.sub("", text).strip(), "CSS contains unsupported or incomplete rules"
    rules = {}
    for match in block.finditer(text):
        selector = " ".join(match[1].split())
        assert selector and selector not in rules, f"duplicate CSS selector: {selector}"
        declarations = {}
        for item in match[2].split(";"):
            if not item.strip():
                continue
            assert ":" in item, f"invalid CSS declaration: {item}"
            name, value = (part.strip().lower() for part in item.split(":", 1))
            assert name and value and name not in declarations, f"duplicate CSS property: {name}"
            declarations[name] = " ".join(value.split())
        rules[selector] = declarations
    return rules


def run_check(check) -> None:
    try:
        check()
    except Exception as exc:
        print(f"FAIL: {exc}")
        raise SystemExit(1) from exc
    print("PASS")
