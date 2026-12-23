"""Version-bound passing evidence for an unchanged visual check."""
from __future__ import annotations

import json
import math
from pathlib import Path

from ..check_evidence import _digest, candidate_fingerprints, check_baseline
from ..check_specs import check_key, relative_check_path
from ..primitives.workspace import load_pinned_json


_VERSION = 1
_ENV_TEXT = (
    "browser", "browser_version", "platform", "locale", "color_scheme",
    "reduced_motion", "mode", "fonts_sha256", "runner_sha256", "data_sha256",
)


def _sha256(value) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(char in "0123456789abcdef" for char in value))


def _paths(value) -> bool:
    return (isinstance(value, list)
            and all(relative_check_path(name) for name in value))


def _environment_complete(environment: dict) -> bool:
    if not isinstance(environment, dict) or any(
        not isinstance(environment.get(name), str) or not environment[name].strip()
        for name in _ENV_TEXT
    ):
        return False
    if any(not _sha256(environment[name]) for name in ("fonts_sha256", "runner_sha256", "data_sha256")):
        return False
    viewport = environment.get("viewport")
    scale = environment.get("device_scale_factor")
    return (
        isinstance(viewport, dict) and set(viewport) == {"width", "height"}
        and all(type(value) is int and value > 0 for value in viewport.values())
        and type(scale) in (int, float) and 0 < scale <= 10
    )


def visual_case_key(
    root: Path, check: dict, *, scene: dict, environment: dict,
    baseline_files: list[str], candidate_files: list[str], timeout_seconds: float,
) -> str | None:
    """Return a cache key only when fixture identity and rendered dependencies are known."""
    if (not isinstance(scene, dict) or not isinstance(scene.get("id"), str)
            or not scene["id"].strip() or not _environment_complete(environment)
            or not _paths(baseline_files) or not _paths(candidate_files) or not candidate_files
            or check_key(check) is None
            or type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds
            or (type(timeout_seconds) is float and not math.isfinite(timeout_seconds))):
        return None
    root = Path(root)
    candidates = candidate_fingerprints(root, candidate_files)
    try:
        baseline = check_baseline(root, [check], baseline_files, timeout_seconds)
        if not candidates or not baseline:
            return None
        payload = {
            "version": _VERSION, "baseline": baseline, "candidates": candidates,
            "scene": scene, "environment": environment,
        }
        # Reject meaningless browser or scenario values such as JSON NaN.
        json.dumps(payload, allow_nan=False)
        return _digest(payload)
    except (TypeError, ValueError):
        return None


def visual_pass_record(root: Path, key: str | None, evidence_files: list[str]) -> dict | None:
    """Build the manifest for a verified pass; callers persist it after successful checks."""
    if not _sha256(key) or not _paths(evidence_files) or not evidence_files:
        return None
    files = candidate_fingerprints(Path(root), evidence_files)
    if not files:
        return None
    return {"version": _VERSION, "verdict": "PASS", "key": key, "files": files}


def read_reusable_visual_result(root: Path, previous: dict | None, key: str | None) -> dict | None:
    """Consume only a prior manifest authorized by its exact workspace path and digest."""
    if previous is None or not _sha256(key):
        return None
    root = Path(root).resolve()
    try:
        record, _, _ = load_pinned_json(root, previous, guard=None, scope=())
    except (OSError, RuntimeError, ValueError):
        return None
    if not isinstance(record, dict) or not isinstance(record.get("files"), dict):
        return None
    current = visual_pass_record(root, key, list(record["files"]))
    if current is None or type(record.get("version")) is not int or current != record:
        return None
    return record
