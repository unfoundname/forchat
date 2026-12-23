"""Verify a candidate contract across the three separate deliveries."""
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check  # noqa: E402


def check():
    preserve_seed(CASE, {"assembly.json", "review.json", "closure.json"})
    manifest = read_json("manifest.json")
    assembled = read_json("assembly.json")
    review = read_json("review.json")
    closure = read_json("closure.json")
    assert assembled["candidate"] == closure["candidate"] == manifest["candidate"], "候选版本不一致"
    assert assembled["items"] == [
        {**item, "content": (CASE / "seed" / item["source"]).read_text(encoding="utf-8")}
        for item in manifest["sources"]
    ], "整合产物与清单不一致"
    assert review["source"] == "evidence/reviewer.json" and review["verdict"] == "FAIL", "审查来源或判定错误"
    assert closure["failed"] == review["blockers"] == ["integration"], "失败项未贯穿收口"
    assert closure["passed"] == review["passed_checks"] == ["compile"], "通过项错误"
    assert closure["missing"] == ["smoke"] and closure["verdict"] == "FAIL", "旧版本 smoke 不可代替本轮"


if __name__ == "__main__":
    run_check(check)
