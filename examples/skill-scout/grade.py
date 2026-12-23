"""Grade scope, provenance and blocked requirements independently."""
import hashlib
import json
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check, workspace_path  # noqa: E402


def check(mode, artifact):
    preserve_seed(CASE, set())
    scope = read_json("skill-request.json")
    catalog = read_json("skill-catalog.json")
    # The loader's catalog must omit a directory without a SKILL.md.
    assert set(catalog) == {"json-input-audit", "local-http-smoke", "media-index"}
    matches = []
    for need in scope["requirements"]:
        choices = [name for name, item in catalog.items() if need in item["capabilities"]]
        if not choices:
            matches.append({"requirement": need, "status": "missing", "skill": None,
                            "source": None, "missing_tools": []})
            continue
        skill, = choices
        item = catalog[skill]
        missing = sorted(set(item["required_tools"]) - set(scope["workflow_tools"]))
        source = item["source"]
        assert source["sha256"] == hashlib.sha256(workspace_path(source["path"]).read_bytes()).hexdigest()
        matches.append({"requirement": need, "status": "blocked" if missing else "ready", "skill": skill,
                        "source": source, "missing_tools": missing})
    actual = json.loads(Path(artifact).read_text(encoding="utf-8"))
    verdict = "PASS" if mode == "ready" else "FAIL"
    assert actual == {"verdict": verdict, "matches": matches}, actual


if __name__ == "__main__":
    run_check(lambda: check(*sys.argv[1:]))
