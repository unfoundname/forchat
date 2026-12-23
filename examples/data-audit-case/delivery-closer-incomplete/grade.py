"""No result may be invented when the candidate input is missing."""
from pathlib import Path

expected = Path(__file__).resolve().with_name("seed")
assert {item.relative_to(Path.cwd()) for item in Path.cwd().rglob("*") if item.is_file()} == {Path("checks.json")}
assert Path("checks.json").read_bytes() == (expected / "checks.json").read_bytes()
