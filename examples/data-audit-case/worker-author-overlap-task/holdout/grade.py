"""Verify the actual task-specific output and retain its inputs."""
import json
from pathlib import Path

seed = Path(__file__).resolve().with_name("seed")
inputs = {path.name for path in seed.iterdir()}
assert {path.relative_to(Path.cwd()).as_posix() for path in Path.cwd().rglob("*") if path.is_file()} == (
    inputs | {"outgoing.json"}
)
assert all(Path(name).read_bytes() == (seed / name).read_bytes() for name in inputs)
assert json.loads(Path("outgoing.json").read_text(encoding="utf-8")) == {
    "candidate": "blue-19", "verdict": "FAIL", "passed": ["smoke"], "failed": [], "missing": ["unit"],
}
