"""Load the authored scope and check that the independent fixture was retained."""
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
WORKER = Path("workers/locale-key-auditor")
OUTPUTS = {WORKER / name for name in (
    "worker.json", "role.md", "case/fixture.json", "case/grade.py", "case/seed/en.json", "case/seed/zh.json",
)}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def checks():
    profile = read_json("runtime.json")
    sys.path.insert(0, profile["repository"])
    from forchat.evaluation_cases import load_case
    from forchat.primitives import WorkflowDef
    from forchat.primitives.worker_catalog import load_worker_catalog

    manifest = read_json(WORKER / "worker.json")
    assert set(manifest) <= {"name", "description", "role_file", "can_spawn", "tools",
                             "context_tokens", "budget", "max_rounds", "max_steps"}, manifest
    assert manifest.get("role_file") == "role.md"
    assert manifest.get("name", WORKER.name) == WORKER.name
    assert manifest.get("can_spawn") == []
    assert set(manifest.get("tools", [])) == {"read", "write_artifact", "report"}
    assert len(manifest["tools"]) == 3
    assert isinstance(manifest.get("description"), str) and manifest["description"].strip()
    role = (WORKER / "role.md").read_text(encoding="utf-8")
    assert role.strip() and "report" in role
    catalog = load_worker_catalog(WORKER.parent)
    workflow = WorkflowDef.from_dict({
        "name": "validate-locale-template", "entry": WORKER.name,
        "workers": {WORKER.name: {"use": WORKER.name}},
    }, base_dir=WORKER, known_tools=set(profile["available_tools"]), worker_catalog=catalog)
    assert not workflow.workers[WORKER.name].can_spawn
    case = WORKER / "case"
    assert read_json(case / "fixture.json") == read_json("provided/fixture.json")
    assert (case / "grade.py").read_text(encoding="utf-8").rstrip("\n") == (
        Path("provided/grade.py").read_text(encoding="utf-8").rstrip("\n")
    )
    for name in ("en.json", "zh.json"):
        assert read_json(case / "seed" / name) == read_json(Path("provided") / name)
    assert load_case(case).fixture.id == "locale-placeholders-defect"
    print("worker catalog, tool scope and approved fixed case loaded")


if __name__ == "__main__":
    checks()
