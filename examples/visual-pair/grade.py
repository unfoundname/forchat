"""Oracle for a frozen, original visual pair."""
import json
import sys
from pathlib import Path

from PIL import Image, ImageChops

kind, artifact = sys.argv[1:]
seed = Path(__file__).resolve().parent / "seed"
for path in seed.glob("*"):
    if path.is_file():
        assert Path(path.name).read_bytes() == path.read_bytes(), f"changed input: {path.name}"
for path in Path.cwd().rglob("*"):
    if path.is_file() and ".screenshots" not in path.parts:
        assert (seed / path.relative_to(Path.cwd())).is_file(), f"unexpected workspace output: {path.name}"
review = json.loads(Path(artifact).read_text(encoding="utf-8"))
if kind == "layout_inspector":
    assert review == {
        "selector": "#status", "reference_box": [40, 80, 80, 40],
        "candidate_box": [40, 92, 80, 40], "delta_xywh": [0, 12, 0, 0], "verdict": "FAIL",
    }
else:
    with Image.open(seed / "reference.png") as reference, Image.open(seed / "candidate.png") as candidate:
        assert reference.size == candidate.size == (320, 240)
        diff = ImageChops.difference(reference.convert("RGB"), candidate.convert("RGB"))
        count = sum(max(pixel) > 24 for pixel in diff.getdata())
        fraction = round(count / (320 * 240) * 100, 2)
    assert fraction == 2.5
    assert review == {"viewport": [320, 240], "changed_percent": fraction, "verdict": "FAIL"}
