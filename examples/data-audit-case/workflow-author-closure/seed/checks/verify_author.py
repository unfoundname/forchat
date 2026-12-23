"""Load the authored workflow and its supplied validation plan."""
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
PACKAGE = Path("batch-closure")
OUTPUTS = {PACKAGE / name for name in (
    "workflow.json", "workflow.package.json", "prompts/root.md", "validation.plan.json",
)}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def checks():
    profile = read_json("runtime.json")
    sys.path.insert(0, profile["repository"])
    from forchat.primitives import WorkflowDef
    from forchat.primitives.worker_catalog import load_worker_catalog
    from forchat.workflow_package import load_from_dir
    from forchat.workflow_validation import load_validation_plan

    metadata = load_from_dir(PACKAGE)
    assert metadata["id"] == "batch-closure" and metadata["entry"] == "workflow.json"
    assert metadata.get("permissions") == ["filesystem"]
    path = PACKAGE / metadata["entry"]
    raw = read_json(path)
    assert raw["workers"]["closer"] == {"use": "delivery_closer"}
    assert raw["workers"]["root"]["role_file"] == "prompts/root.md"
    assert set(raw["workers"]["root"]) <= {"description", "role_file", "tools", "can_spawn", "min_children",
                                         "max_rounds", "max_steps", "budget", "context_tokens"}
    catalog = load_worker_catalog(Path(profile["repository"]) / "extensions/official_workers/workers")
    workflow = WorkflowDef.load(path, known_tools=set(profile["available_tools"]), worker_catalog=catalog)
    assert workflow.entry == "root" and set(workflow.workers) == {"root", "closer"}
    root = workflow.workers["root"]
    assert root.can_spawn == ["closer"] and root.min_children == 2
    assert root.role.strip()
    assert set(root.tools) == {"spawn_batch", "wait_workers", "read_worker_report", "report"}
    assert set(workflow.limits) <= {"max_concurrent", "max_depth", "max_total_workers", "shared_workspace",
                                    "max_wall_seconds", "max_total_hard_tokens"}
    assert all(workflow.limits.get(key) == value for key, value in {
        "max_concurrent": 2, "max_depth": 1, "max_total_workers": 3, "shared_workspace": True,
    }.items())
    plan = PACKAGE / "validation.plan.json"
    assert read_json(plan) == read_json("supplied-plan.json")
    workers, integration = load_validation_plan(plan, workflow, allowed_roots=tuple(
        Path(path) for path in profile["case_roots"]
    ))
    assert [case.fixture.id for case in workers["closer"]] == ["delivery-closer-ready", "delivery-closer"]
    assert [case.fixture.id for case in integration] == ["workflow-batch-closure"]
    print("package, catalog reuse, restricted tools and validation plan loaded")


if __name__ == "__main__":
    checks()
