"""Observe repeats in fresh directories and capture actual exit status and hashes."""
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def replay(input_path, seed):
    args = ["emit_scores.py", input_path, str(seed)]
    with TemporaryDirectory(prefix="fixed-repro-") as folder:
        workspace = Path(folder)
        shutil.copy2("emit_scores.py", workspace)
        if Path(input_path).is_file():
            target = workspace / input_path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(input_path, target)
        result = subprocess.run([sys.executable, *args], cwd=workspace, capture_output=True,
                                encoding="utf-8", errors="replace", timeout=8)
    digest = None
    if result.returncode == 0:
        data = json.dumps(json.loads(result.stdout), sort_keys=True, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
    return {"argv": args, "returncode": result.returncode, "result_sha256": digest,
            "stderr": result.stderr.strip()}


if __name__ == "__main__":
    recipe = json.loads(Path("recipe.json").read_text(encoding="utf-8"))
    seed, primary = recipe["seed"], recipe["input"]
    results = {
        "version": recipe["version"], "seed": seed,
        "input_sha256": hashlib.sha256(Path(primary).read_bytes()).hexdigest(),
        "clean": [replay(primary, seed), replay(primary, seed)],
        "blocked": replay(recipe["blocked_input"], seed),
    }
    print(json.dumps(results, ensure_ascii=False))
