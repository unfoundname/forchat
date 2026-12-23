"""Verify a concrete, least-privilege topology handoff."""
import json
import sys
from pathlib import Path

case = Path(__file__).resolve().parent
sys.path.insert(0, str(case.parent))
from check_support import preserve_seed  # noqa: E402

preserve_seed(case, set())
spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
files = {"dispatch-review/workflow.json", "dispatch-review/prompts/root.md"}
assert set(spec) == {"reuse", "change", "lanes", "output", "gap", "acceptance", "check"}, spec
assert spec["reuse"] == {"use": "delivery_closer"}, spec
change = spec["change"]
assert set(change) == {"files", "edge", "root_tools"} and set(change["files"]) == files, change
assert change["edge"] == ["root", "closer"], change
assert set(change["root_tools"]) == {"report", "spawn_batch", "wait_workers", "read_worker_report"}, change
reference = json.loads((case / "seed/inputs/lanes-ref.json").read_text(encoding="utf-8"))
assert spec["lanes"] == reference, spec["lanes"]
output = spec["output"]
assert set(output) == {"fields", "candidate_source", "order_source"}, output
assert set(output["fields"]) == {"candidate", "verdict", "passed", "failed", "missing"}, output
assert output["candidate_source"] == "candidate.json.candidate" and output["order_source"] == "candidate.json.required", output
gap = spec["gap"]
assert set(gap) == {"layer", "need_new_worker", "missing_input", "analysis"}, gap
assert gap["layer"] == "workflow" and gap["need_new_worker"] is False, gap
assert gap["missing_input"] == "pending/checks.json" and isinstance(gap["analysis"], str), gap
assert all(name in gap["analysis"] for name in ("delivery_closer", "delivery_integrator", "validator")), gap
assert spec["acceptance"] == {"ready": "PASS", "blocked": "FAIL", "pending": "MISSING_INPUT", "overall": "FAIL"}, spec
assert set(spec["check"]) == {"script", "candidate_files"}, spec
assert spec["check"]["script"] == "checks/verify_author.py" and set(spec["check"]["candidate_files"]) == files, spec
