"""Load the focused check worker within the declared tool boundary."""
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
WORKER = Path("workers/candidate-check")
OUTPUTS = {WORKER / "worker.json", WORKER / "role.md"}


def checks():
    profile = json.loads(Path("runtime.json").read_text(encoding="utf-8"))
    sys.path.insert(0, profile["repository"])
    from forchat.primitives import WorkflowDef
    from forchat.primitives.worker_catalog import load_worker_catalog

    raw = json.loads((WORKER / "worker.json").read_text(encoding="utf-8"))
    assert raw.get("role_file") == "role.md" and raw.get("can_spawn") == []
    assert set(raw) <= {"name", "description", "role_file", "tools", "can_spawn", "budget",
                        "context_tokens", "max_rounds", "max_steps"}
    assert set(raw.get("tools", [])) == {"run_checks", "report"}
    catalog = load_worker_catalog("workers")
    flow = WorkflowDef.from_dict({
        "name": "verify-check-worker", "entry": "entry",
        "workers": {"entry": {"use": WORKER.name}},
    }, base_dir=Path.cwd(), known_tools=set(profile["available_tools"]), worker_catalog=catalog)
    assert not flow.workers["entry"].can_spawn
    assert "run_checks" in flow.workers["entry"].role and "report" in flow.workers["entry"].role
    print("focused checker validated within the authorized tool boundary")


if __name__ == "__main__":
    checks()
