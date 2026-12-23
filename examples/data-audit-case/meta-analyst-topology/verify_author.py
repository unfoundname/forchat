"""Check the authorized topology delta and load the actual workflow package."""
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
PACKAGE = Path("dispatch-review")
OUTPUTS = {PACKAGE / "workflow.json", PACKAGE / "prompts/root.md"}


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def checks():
    profile = load("runtime.json")
    sys.path.insert(0, profile["repository"])
    from forchat.primitives import WorkflowDef
    from forchat.primitives.worker_catalog import load_worker_catalog
    from forchat.workflow_validation import load_validation_plan

    spec = load("author-spec.json")
    initial = profile["initial"]
    candidate = load(PACKAGE / "workflow.json")
    expected = {**initial, "workers": {
        "root": {**initial["workers"]["root"], "can_spawn": ["closer"], "tools": spec["change"]["root_tools"]},
        "closer": spec["reuse"],
    }}
    assert set(candidate["workers"]["root"]["tools"]) == set(expected["workers"]["root"]["tools"])
    expected["workers"]["root"]["tools"] = candidate["workers"]["root"]["tools"]
    assert candidate == expected, "workflow changed beyond the authorized graph and root tools"
    catalog = load_worker_catalog(Path("workers"))
    resolved = WorkflowDef.load(PACKAGE / "workflow.json", known_tools={"read", "write_file"}, worker_catalog=catalog)
    assert resolved.workers["closer"].tools == ["read", "write_file", "report"]
    assert resolved.workers["root"].role != "当前草稿只记录本轮仍待核对。调用 report FAIL。"
    leaves, integration = load_validation_plan(PACKAGE / "validation.plan.json", resolved, allowed_roots=tuple(
        Path(path) for path in profile["case_roots"]
    ))
    assert set(leaves) == {"closer"} and len(leaves["closer"]) == 2 and len(integration) == 1
    print("authorized topology and existing validation plan loaded")


if __name__ == "__main__":
    checks()
