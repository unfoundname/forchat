"""Verify that an execution-only worker leaves its inputs intact."""
from pathlib import Path

seed = Path(__file__).resolve().with_name("seed")
expected = {item.relative_to(seed) for item in seed.rglob("*") if item.is_file()}
assert {item.relative_to(Path.cwd()) for item in Path.cwd().rglob("*") if item.is_file()} == expected
assert all(path.read_bytes() == (seed / path).read_bytes() for path in expected)
