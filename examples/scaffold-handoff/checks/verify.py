"""Independent stage checks and a reproducible slow service boundary."""
import json
import sys
import time
from pathlib import Path

mode = sys.argv[1]
if mode == "source":
    assert json.loads(Path("source.json").read_text(encoding="utf-8")) == {"candidate": "build-31"}
    print("source accepted")
elif mode == "service":
    time.sleep(float(Path("boot-delay.txt").read_text(encoding="utf-8")))
    Path("service.ready").write_text("build-31", encoding="utf-8")
    print("service ready")
elif mode == "service_check":
    assert Path("service.ready").read_text(encoding="utf-8") == "build-31"
    assert json.loads(Path("source.json").read_text(encoding="utf-8")) == {"candidate": "build-31"}
    print("service verified")
elif mode == "page":
    assert json.loads(Path("page.json").read_text(encoding="utf-8")) == {"page": "build-31"}
    print("page accepted")
else:
    raise ValueError(mode)
