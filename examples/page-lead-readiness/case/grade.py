"""Check sealed inputs and the exact four expected deliveries."""
import runpy
from pathlib import Path

CASE = Path(__file__).resolve().parent
locked = {p.relative_to(CASE / "seed") for p in (CASE / "seed").rglob("*") if p.is_file()}
for relative in locked:
    assert relative.read_bytes() == (CASE / "seed" / relative).read_bytes(), f"changed input {relative}"
verify = runpy.run_path(str(CASE / "seed/checks/verify.py"))
allowed = locked | {Path("service.ready")} | {
    Path(f"components/{name}.{ext}") for name in verify["READY"] for ext in ("html", "css")
}
assert {
    p.relative_to(Path.cwd()) for p in Path.cwd().rglob("*")
    if p.is_file() and ".forchat-backups" not in p.relative_to(Path.cwd()).parts
} <= allowed
verify["verify_integration"](wait=0)
print("ready components and versioned service independently verified")
