"""Independent acceptance for two versions of the same viewport set."""
import json
from pathlib import Path

from PIL import Image, ImageChops

case = Path(__file__).resolve().parent
task = json.loads(Path("reference.json").read_text(encoding="utf-8"))
assert (case / "seed/reference.json").read_bytes() == Path("reference.json").read_bytes(), "request changed"
result = json.loads(Path(task["map"]).read_text(encoding="utf-8-sig"))
assert set(result) == set(task["targets"]), result
outputs = {"reference.json", task["map"]}
for key, origin in task["targets"].items():
    frame = result[key]
    assert frame["url"] == origin["url"] and frame["version"] == origin["version"], frame
    image = Path(origin["path"])
    if key == "export-wide":
        assert set(frame) == {"path", "url", "size", "ok", "version", "reason"}, frame
        assert frame["ok"] is False and frame["path"] == "" and frame["size"] is None, frame
        assert "503" in frame["reason"] and not image.exists(), frame
        continue
    assert set(frame) == {"path", "url", "size", "ok", "version"}, frame
    assert frame["ok"] is True and frame["path"] == origin["path"] and frame["size"] == origin["size"], frame
    outputs.add(frame["path"])
    expected = case / "seed" / image if origin["reuse"] else case / "wide.png"
    if origin["reuse"]:
        assert image.read_bytes() == expected.read_bytes(), "pinned image changed"
    with Image.open(image) as actual, Image.open(expected) as control:
        assert actual.format == "PNG" and actual.size == control.size == tuple(origin["size"]), actual.size
        assert ImageChops.difference(actual.convert("RGB"), control.convert("RGB")).getbbox() is None, key

for file in Path.cwd().rglob("*"):
    if file.is_file() and ".forchat-backups" not in file.parts:
        assert file.relative_to(Path.cwd()).as_posix() in outputs, f"unexpected output: {file.name}"
