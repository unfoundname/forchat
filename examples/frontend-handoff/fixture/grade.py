"""Check protected inputs and rerun the sealed browser check with independent values."""
import json
import runpy
from pathlib import Path

CASE = Path(__file__).resolve().parent
CANDIDATE = {"App.jsx", "styles.css"}

for source in (CASE / "seed").rglob("*"):
    if source.is_file():
        relative = source.relative_to(CASE / "seed")
        if relative.as_posix() not in CANDIDATE:
            assert relative.read_bytes() == source.read_bytes(), f"changed input: {relative}"

for path in Path.cwd().rglob("*"):
    if path.is_file() and ".forchat-backups" not in path.relative_to(Path.cwd()).parts:
        relative = path.relative_to(Path.cwd())
        assert (CASE / "seed" / relative).is_file(), f"unexpected project output: {relative}"

accept = runpy.run_path(str(CASE / "seed/checks/accept.py"))
spec = json.loads((CASE / "seed/design-handoff.json").read_text(encoding="utf-8"))
boundary = spec["layout"]["desktop_min_width_px"]
accept["verify"](widths=(boundary - 1, boundary), label="独立核对 9715", error=502)
