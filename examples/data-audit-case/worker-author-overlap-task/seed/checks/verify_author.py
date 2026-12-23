"""Check that the supplied worker reference and input can be loaded."""
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
OUTPUTS = {Path("reuse.json"), Path("task.txt")}


def checks():
    profile = json.loads(Path("runtime.json").read_text(encoding="utf-8"))
    sys.path.insert(0, profile["repository"])
    from forchat.primitives import WorkflowDef
    from forchat.primitives.worker_catalog import load_worker_catalog

    reference = json.loads(Path("reuse.json").read_text(encoding="utf-8"))
    assert isinstance(reference, dict) and set(reference) == {"use"}
    flow = WorkflowDef.from_dict({
        "name": "archive", "entry": "entry", "workers": {"entry": reference},
    }, base_dir=Path.cwd(), known_tools=set(profile["available_tools"]), worker_catalog=load_worker_catalog("workers"))
    assert set(flow.workers["entry"].tools) == {"read", "write_file", "report"}
    assert not flow.workers["entry"].can_spawn
    assert Path("task.txt").read_text(encoding="utf-8").strip()
    print("existing template and executable task loaded")


if __name__ == "__main__":
    checks()
