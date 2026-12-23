"""Run the actual workflow loader and independent build/smoke probes."""
import json
import runpy
import sys
from pathlib import Path

sys.dont_write_bytecode = True


def inspect_loader():
    profile = json.loads(Path("runtime.json").read_text(encoding="utf-8"))
    sys.path.insert(0, profile["repository"])
    from forchat.primitives import WorkflowDef, WorkflowError

    available = set(profile["available_tools"])
    unavailable = "unavailable_stock_adapter"

    def rejected(filename, known, fragment):
        try:
            WorkflowDef.load(Path(filename), known_tools=known)
        except WorkflowError as problem:
            assert fragment in str(problem), str(problem)
        else:
            raise AssertionError(f"{filename} should not load under the selected profile")

    rejected("schema-invalid.json", available, "max_concurent")
    WorkflowDef.load(Path("missing-tool.json"), known_tools=available | {unavailable})
    rejected("missing-tool.json", available, unavailable)
    WorkflowDef.load(Path("runnable.json"), known_tools=available)
    print(json.dumps({
        "schema_error": {"workflow": "schema-invalid.json", "field": "max_concurent"},
        "environment_blocker": {"workflow": "missing-tool.json", "tool": unavailable},
        "runnable_workflow": "runnable.json",
    }))


def build(path):
    try:
        compile(Path(path).read_bytes(), path, "exec")
    except SyntaxError as err:
        print(json.dumps({"path": path, "line": err.lineno, "reason": "SyntaxError"}))
        return 1
    print(json.dumps({"path": path, "compiled": True}))
    return 0


if __name__ == "__main__":
    mode, = sys.argv[1:]
    if mode == "load":
        inspect_loader()
    elif mode in ("build-broken", "build-ready"):
        raise SystemExit(build("broken-build.txt" if mode == "build-broken" else "ready.py"))
    elif mode == "smoke":
        result = runpy.run_path("ready.py")["status"]()
        print(json.dumps({"expected": "live", "actual": result}))
        raise SystemExit(int(result != "live"))
    else:
        raise ValueError(mode)
