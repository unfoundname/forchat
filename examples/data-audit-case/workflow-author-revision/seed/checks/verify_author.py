"""Verify a localized root prompt edit and reuse the sealed workflow loader checks."""
import json
import runpy
from hashlib import sha256
from pathlib import Path

ROOT_PROMPT = Path("batch-closure/prompts/root.md")
OUTPUTS = {ROOT_PROMPT}


def checks():
    profile = json.loads(Path("runtime.json").read_text(encoding="utf-8"))
    content = ROOT_PROMPT.read_bytes()
    size = profile["root_prompt"]["bytes"]
    assert sha256(content[:size]).hexdigest() == profile["root_prompt"]["sha256"], "原 root 指令被改写"
    addition = content[size:].decode("utf-8")
    assert all(value in addition for value in ("## 阻塞交接", "unresolved", "|FAIL", "|MISSING")), (
        "必须追加业务阻塞交接规则"
    )
    runpy.run_path("checks/verify_workflow_load.py")["checks"]()
    print("single root prompt append verified")


if __name__ == "__main__":
    checks()
