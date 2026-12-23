"""Check the assembled candidate and all original inputs."""
import json
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, run_check  # noqa: E402


def check():
    preserve_seed(CASE, {"assembly.json"})
    manifest = json.loads((CASE / "seed/manifest.json").read_text(encoding="utf-8"))
    expected = {"candidate": manifest["candidate"], "items": [
        {**item, "content": (CASE / "seed" / item["source"]).read_text(encoding="utf-8")}
        for item in manifest["sources"]
    ]}
    assert Path("assembly.json").is_file(), "缺少 assembly.json"
    assert json.loads(Path("assembly.json").read_text(encoding="utf-8")) == expected, "整合产物内容、来源或顺序不符"


if __name__ == "__main__":
    run_check(check)
