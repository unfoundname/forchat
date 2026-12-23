import runpy
import sys
from pathlib import Path


candidate = runpy.run_path("keys.py")
sample = "  Straße  "
expected = "strasse" if sys.argv[1] == "fixed" else "Straße"
assert candidate["key"](sample) == expected
assert candidate["display"](sample) == "Straße"
assert candidate["key"]("  ") == ""
seed = Path(__file__).resolve().parent / "seed"
assert Path("verify.py").read_bytes() == (seed / "verify.py").read_bytes()
if sys.argv[1] == "original":
    assert Path("keys.py").read_bytes() == (seed / "keys.py").read_bytes()
