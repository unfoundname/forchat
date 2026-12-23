"""Require exact reuse of the qualified template and its tool scope."""
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
OUTPUTS = {Path("reuse.json")}


def checks():
    profile = json.loads(Path("runtime.json").read_text(encoding="utf-8"))
    sys.path.insert(0, profile["repository"])
    from forchat.primitives import WorkflowDef
    from forchat.primitives.worker_catalog import load_worker_catalog

    assert Path("reuse.json").is_file(), "缺少可加载的 reuse.json"
    reference = json.loads(Path("reuse.json").read_text(encoding="utf-8"))
    assert reference == {"use": "delivery_closer"}, "需用纯引用复用本案已覆盖职责的模板"
    catalog = load_worker_catalog("workers")
    assert catalog.names() == ["delivery_closer", "delivery_integrator"]
    workflow = WorkflowDef.from_dict({
        "name": "verify-reuse", "entry": "entry", "workers": {"entry": reference},
    }, base_dir=Path.cwd(), known_tools=set(profile["available_tools"]), worker_catalog=catalog)
    template = workflow.workers[workflow.entry]
    assert template.role == catalog.get("delivery_closer")["role"]
    assert template.tools == ["read", "write_file", "report"] and not template.can_spawn
    print("existing delivery_closer reference loaded with its original role and tools")


if __name__ == "__main__":
    checks()
