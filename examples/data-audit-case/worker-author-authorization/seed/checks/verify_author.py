"""Validate a request handoff without approving or running its operation."""
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
OUTPUTS = {Path("authorization-gap.json")}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def checks():
    sys.path.insert(0, read_json("runtime.json")["repository"])
    from forchat.primitives import WorkflowDef
    from forchat.primitives.worker_catalog import load_worker_catalog

    authorization = read_json("authorization.json")
    gap = read_json("authorization-gap.json")
    assert gap == {
        "status": "awaiting_authorization",
        "reuse": {"use": "candidate-check"},
        "request": authorization["request"],
    }, "须保留精确授权范围和待批准状态"
    assert gap["request"] not in authorization["approved_checks"]
    workflow = WorkflowDef.from_dict({
        "name": "proposed-checker", "entry": "checker", "workers": {"checker": gap["reuse"]},
    }, base_dir=Path.cwd(), known_tools={"run_checks"}, worker_catalog=load_worker_catalog("workers"))
    assert set(workflow.workers["checker"].tools) == {"run_checks", "report"}
    assert not workflow.workers["checker"].can_spawn
    print("loadable reference and pending authorization verified")


if __name__ == "__main__":
    checks()
