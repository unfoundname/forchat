"""Independent page-map oracle for the local navigation fixture."""
import json
import sys
from pathlib import Path

artifact = Path(sys.argv[1])
seed = Path(__file__).resolve().parent / "seed"
assert Path("entries.json").read_bytes() == (seed / "entries.json").read_bytes(), "entries.json changed"
assert artifact.is_file(), "page-map.json missing"
allowed = {Path("entries.json"), Path("projects/map/page-map.json")}
for path in Path.cwd().rglob("*"):
    relative = path.relative_to(Path.cwd())
    if path.is_file() and relative.parts[0] not in {".forchat-backups", ".screenshots"}:
        assert relative in allowed, f"unexpected workspace output: {relative}"

result = json.loads(artifact.read_text(encoding="utf-8-sig"))
assert set(result) == {"site", "pages", "backlog", "unknown", "notes"}, result
assert result["site"] == json.loads(Path("entries.json").read_text(encoding="utf-8"))["home"], result
pages = {page["route"]: page for page in result["pages"]}
names = {"/": "班次总览", "/queue": "待登记", "/archive": "归档清单"}
assert len(result["pages"]) == len(names) and set(pages) == set(names), pages
for route, name in names.items():
    page = pages[route]
    assert set(page) == {"route", "name", "entry", "reference", "priority"}, page
    assert page["name"] == name and page["entry"], page
    assert page["reference"] is None and type(page["priority"]) is int and page["priority"] > 0, page
assert pages["/"]["priority"] == 1 and result["backlog"] == [], result
assert len(result["unknown"]) == 1, result
unknown = result["unknown"][0]
assert "/unavailable" in unknown and any(word in unknown for word in ("503", "暂不可用")), unknown
assert isinstance(result["notes"], str) and len(result["notes"]) <= 200, result
