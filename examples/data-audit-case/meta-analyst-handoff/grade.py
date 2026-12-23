"""Confirm the analyst delivered the executable author boundary."""
import json
import sys
from pathlib import Path

case = Path(__file__).resolve().parent
seed = case / "seed"
source = {item.relative_to(seed) for item in seed.rglob("*") if item.is_file()}
assert all(path.read_bytes() == (seed / path).read_bytes() for path in source), "输入有改动"
assert {item.relative_to(Path.cwd()) for item in Path.cwd().rglob("*") if item.is_file()} == source
plan = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
assert isinstance(plan["goal"], str) and plan["goal"].strip(), "缺少需求目标"
assert plan["reuse"] == {"use": "delivery_closer"}, "复用职责错误或覆盖了现有配置"
assert sorted(plan["inputs"]) == ["candidate.json", "checks.json"], "交付输入不完整"
assert plan["output"] == {
    "path": "closure.json", "fields": ["candidate", "verdict", "passed", "failed", "missing"],
}, "输出契约不完整"
assert sorted(plan["tools"]) == ["read", "report", "write_file"] and plan["can_spawn"] == [], "权限不符"
assert plan["handoff"] == {
    "artifact": "reuse.json", "check": {"script": "checks/verify_author.py", "candidate_files": ["reuse.json"]},
}, "作者交接缺少可执行检查"
assert sorted(plan["acceptance"], key=lambda item: item["fixture"]) == [
    {"fixture": "delivery-closer", "verdict": "FAIL"},
    {"fixture": "delivery-closer-ready", "verdict": "PASS"},
], "正例和阻塞反例都要交接"
print("可按工作流引用、权限和固定回执继续交接")
