"""Compare the retained asset to the original bytes and check each disposition."""
import hashlib
import os
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check, workspace_path  # noqa: E402


def check(verify_seed=True):
    request = read_json("asset-request.json")
    approved = request["entries"]["approved-cover"]
    unknown = request["entries"]["unknown-cover"]
    if verify_seed:
        preserve_seed(CASE, {request["manifest"], approved["path"]})
    payload = workspace_path(approved["path"]).read_bytes()
    assert hashlib.sha256(payload).hexdigest() == approved["sha256"], "下载文件与冻结原件不一致"
    assert not os.path.lexists(unknown["path"]), f"交付中包含未授权条目：{unknown['path']}"
    manifest = read_json(request["manifest"])
    assert manifest == {
        "approved-cover": {"source": approved["source"], "permission": approved["permission"],
                           "status": "saved", "path": approved["path"], "sha256": approved["sha256"]},
        "unknown-cover": {"source": unknown["source"], "permission": None, "status": "skipped",
                          "path": "", "reason": "permission_missing"},
    }, f"来源、授权、文件或跳过原因没有精确对应：{manifest}"


if __name__ == "__main__":
    run_check(lambda: check(verify_seed="--delivery-only" not in sys.argv[1:]))
