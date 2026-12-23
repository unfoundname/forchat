"""Fixture machine check for a shipped image pair and an unchanged control."""
import json
from pathlib import Path

from PIL import Image, ImageChops

package = json.loads(Path("review-package.json").read_text(encoding="utf-8"))
failed = False
for key, page in package["pages"].items():
    reference, candidate = (Path(page[field]) for field in ("reference", "candidate"))
    if not reference.is_file():
        print(f"{key}: UNVERIFIED {reference.as_posix()}")
        continue
    with Image.open(reference) as left, Image.open(candidate) as right:
        assert left.size == right.size == tuple(page["viewport"])
        difference = ImageChops.difference(left.convert("RGB"), right.convert("RGB")).getbbox()
    failed |= difference is not None
    print(f"{key}: {'FAIL' if difference is not None else 'PASS'}")
raise SystemExit(int(failed))
