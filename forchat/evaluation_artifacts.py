"""Route actual worker-owned artifacts to the case's independent checks."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from .check_evidence import file_fingerprints


@dataclass(frozen=True)
class VerifiedArtifact:
    path: Path
    digest: str

    def read_bytes(self) -> bytes:
        content = self.path.read_bytes()
        if sha256(content).hexdigest() != self.digest:
            raise ValueError("verified artifact changed")
        return content


def _artifact_file(run_dir: Path, event: dict) -> VerifiedArtifact | None:
    path = event.get("path")
    digest = event.get("sha256")
    if not isinstance(path, str) or not isinstance(digest, str) or Path(path).anchor:
        return None
    try:
        target = (run_dir / path).resolve()
        root = (run_dir / "artifacts").resolve()
        if not target.is_relative_to(root) or not root.is_relative_to(run_dir.resolve()):
            return None
        return VerifiedArtifact(target, digest) if file_fingerprints(run_dir, [path]) == {path: digest} else None
    except (OSError, RuntimeError, ValueError):
        return None


def verified_artifacts(run_dir, events, *, worker_id, delivery, names):
    """Resolve the current checksummed artifact for each requested name."""
    if run_dir is None or worker_id is None or delivery is None:
        return {}
    records = {event["name"]: event for event in events
               if event.get("type") == "worker_artifact_written" and event.get("worker_id") == worker_id
               and event.get("delivery") == delivery and event.get("name") in names}
    return {name: artifact for name, event in records.items()
            if (artifact := _artifact_file(run_dir, event)) is not None}


def run_case_checks(checks, workspace, timeout, trusted_root, runner, *, run_dir=None, events=(),
                    worker_id=None, delivery=None):
    names = {check["artifact"] for check in checks if "artifact" in check}
    if not names:
        return runner(checks, workspace, timeout, trusted_root=trusted_root)
    artifacts = verified_artifacts(run_dir, events, worker_id=worker_id, delivery=delivery, names=names)
    ready = {}
    results = [None] * len(checks)
    for index, check in enumerate(checks):
        name = check.get("artifact")
        if name is None:
            ready[index] = check
            continue
        artifact = artifacts.get(name)
        if artifact is not None:
            ready[index] = {**check, "args": [*check["args"], str(artifact.path)]}
            continue
        results[index] = {"name": check["name"], "script": check["script"],
                          "status": "fail", "returncode": None, "stdout": "",
                          "stderr": f"缺少当前 worker 的有效附件：{name}", "error": None}
    if ready:
        checked = runner(list(ready.values()), workspace, timeout, trusted_root=trusted_root)
        for index, result in zip(ready, checked["checks"]):
            results[index] = result
    status = "pass" if results and all(result and result["status"] == "pass" for result in results) else "fail"
    return {"status": status, "checks": results}
