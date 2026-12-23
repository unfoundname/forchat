"""Verify the protected inputs and run the sealed authoring checker."""
import runpy
from pathlib import Path

CASE = Path(__file__).resolve().parent
seed = CASE / "seed"
locked = {item.relative_to(seed) for item in seed.rglob("*") if item.is_file()}
checker = runpy.run_path(str(seed / "checks/verify_author.py"))
for path in locked - checker["OUTPUTS"]:
    assert path.read_bytes() == (seed / path).read_bytes(), path
actual = {path.relative_to(Path.cwd()) for path in Path.cwd().rglob("*")
          if path.is_file() and ".forchat-backups" not in path.relative_to(Path.cwd()).parts}
assert actual == locked | checker["OUTPUTS"]
checker["checks"]()
