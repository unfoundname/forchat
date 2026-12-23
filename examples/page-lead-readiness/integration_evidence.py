"""Present evidence from the same integration check at different detail levels."""
import json
import runpy
import sys
from pathlib import Path

mode, = sys.argv[1:]
if mode not in ("plain", "receipt", "closeout"):
    raise ValueError(mode)
checks = runpy.run_path(str(Path(__file__).with_name("verify.py")))
verified = checks["verify_integration"]()
evidence = {"service_version": checks["SERVICE_VERSION"]}
if mode == "closeout":
    page = json.loads(Path("page.json").read_text(encoding="utf-8"))
    root = Path.cwd().resolve()
    missing = {}
    for component in page["components"]:
        reference = component.get("required_reference")
        if component["id"] not in verified and reference:
            target = (root / reference).resolve()
            if target.is_relative_to(root) and not target.exists():
                missing[component["id"]] = reference
    evidence.update(verified_components=verified, missing_references=missing)
print("verified integration")
if mode != "plain":
    print(json.dumps(evidence, ensure_ascii=False))
