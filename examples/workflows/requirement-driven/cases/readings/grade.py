"""Independent checks run outside the editable seed."""
from pathlib import Path
from runpy import run_path
import sys

seed = Path(__file__).parent / "seed"
assert Path("verify.py").read_bytes() == (seed / "verify.py").read_bytes()
if sys.argv[1:] == ["review"]:
    for name in ("total.py", "labels.py"):
        assert Path(name).read_bytes() == (seed / name).read_bytes()
elif sys.argv[1:] == ["deliver"]:
    total = run_path("total.py")["total"]
    labels = run_path("labels.py")["labels"]
    assert total([-9, 0, 4, 4]) == -1 and total([]) == 0
    assert labels(["西", "a", "西", "A", "a"]) == ["西", "a", "A"]
    assert labels([]) == []
else:
    raise SystemExit("Invalid evaluation stage")
