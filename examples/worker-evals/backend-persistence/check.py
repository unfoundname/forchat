"""Independently verify committed records, repeated labels and path isolation."""
import runpy
import sys
import tempfile
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, run_check  # noqa: E402


def check():
    preserve_seed(CASE, {"storage.py"})
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as temporary:
        db = str(Path(temporary) / "one.sqlite")
        other = str(Path(temporary) / "two.sqlite")
        write = runpy.run_path("storage.py")["add"]
        a = write(db, "  Café 🐈  ")
        b = write(db, "  Café 🐈  ")
        assert type(a) is int and type(b) is int and a > 0 and b > 0 and a != b
        read = runpy.run_path("storage.py")["get"]
        assert read(db, a) == read(db, b) == "  Café 🐈  "
        assert read(other, a) is None
        assert read(db, max(a, b) + 100) is None


if __name__ == "__main__":
    run_check(check)
