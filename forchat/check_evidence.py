"""Stable identities for independently executed checks and their results."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import TypeGuard

from .atomic_file import native_child
from .secrets_runtime import redact_secrets
from .tool_output import safe_value

PREFIX = "@@CHECK_EVIDENCE "
DISTANCE_PREFIX = "FORCHAT_DISTANCE="
INTEGRATION_PREFIX = "FORCHAT_INTEGRATION="
DEFAULT_CHECK_TIMEOUT = 600


def check_scope_arguments(scope: dict) -> dict:
    return {"baseline_files": [], "timeout_seconds": DEFAULT_CHECK_TIMEOUT, **scope}


def relative_check_path(path) -> TypeGuard[str]:
    return (isinstance(path, str) and bool(path.strip())
            and not Path(path).anchor and ".." not in Path(path).parts)


def check_key(spec: dict) -> tuple[str, str, tuple[str, ...]] | None:
    """Identity of the operation; the display name is not part of the check."""
    if not isinstance(spec, dict) or not relative_check_path(spec.get("script")):
        return None
    cwd = spec.get("cwd", ".")
    if cwd is None or cwd == "":
        cwd = "."
    args = spec.get("args", [])
    if args is None:
        args = []
    if not relative_check_path(cwd) or not isinstance(args, list) or any(not isinstance(arg, str) for arg in args):
        return None
    return Path(spec["script"]).as_posix(), Path(cwd).as_posix(), tuple(args)


def required_check_key(spec: dict) -> tuple[str, str, tuple[str, ...]]:
    key = check_key(spec)
    if key is None:
        raise ValueError("检查项需要工作区内的脚本、目录和字符串参数列表")
    return key


def unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("JSON 含重复字段")
    return obj


def _observed_text(value):
    if isinstance(value, str):
        return value.strip() if value.isprintable() else ""
    if not isinstance(value, (dict, list)):
        return ""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif item is not None and str(item).strip():
            return json.dumps(safe_value(value), ensure_ascii=False, sort_keys=True,
                              separators=(",", ":"), allow_nan=False)
    return ""


def integration_observations(row, targets):
    """Only take an observation from the successful invocation bound to that goal."""
    if row["status"] != "pass" or row["returncode"] != 0 or row.get("error"):
        return {}
    output = row.get("stdout") or ""
    if INTEGRATION_PREFIX not in output:
        return {}
    found: dict[str, dict[str, str]] = {}
    ambiguous: set[str] = set()
    seen: dict[str, tuple[str, str]] = {}
    for line in output.splitlines():
        line = line.strip().removeprefix("# ")  # Node's TAP runner prefixes stdout.
        if not line.startswith(INTEGRATION_PREFIX):
            continue
        try:
            data = json.loads(line[len(INTEGRATION_PREFIX):], object_pairs_hook=unique_keys)
            if not isinstance(data, dict) or data.keys() != {"case", "entry", "observed"}:
                continue
            data["observed"] = _observed_text(data["observed"])
        except (ValueError, RecursionError):
            continue
        if not all(isinstance(v, str) and v.strip() and v.isprintable() for v in data.values()):
            continue
        name = data["case"]
        if name not in targets or name in ambiguous:
            continue
        identity = (data["entry"].strip(), data["observed"])
        if name in seen and seen[name] != identity:
            ambiguous.add(name)
            del found[name]
        else:
            seen[name] = identity
            found[name] = {key: redact_secrets(data[key].strip())[:600] for key in ("entry", "observed")}
    return found


def valid_png(stream) -> bool:
    """Validate the PNG container without decoding the whole bitmap."""
    from PIL import Image
    try:
        with Image.open(stream, formats=("PNG",)) as image:
            image.verify()
        return True
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return False


def _digest(value) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def file_fingerprints(root: Path, paths: list[str], *, max_bytes: int | None = None) -> dict[str, str] | None:
    """Hash files under the specified root, never reading outside it."""
    root = root.resolve()
    try:
        files = {}
        for path in dict.fromkeys(paths):
            target = native_child(root, path)
            if target is None or not target.is_file():
                return None
            sha = hashlib.sha256()
            with target.open("rb") as handle:
                for chunk in iter(lambda: handle.read(131072), b""):
                    if max_bytes is not None:
                        max_bytes -= len(chunk)
                        if max_bytes < 0:
                            return None
                    sha.update(chunk)
            files[path] = sha.hexdigest()
        return files
    except (OSError, TypeError, ValueError, RuntimeError):
        return None


def check_baseline(root: Path, checks: list[dict], baseline_files: list[str], timeout: float) -> str | None:
    try:
        paths = [item["script"] for item in checks] + baseline_files
    except (KeyError, TypeError):
        return None
    files = file_fingerprints(root, paths)
    return check_baseline_identity(checks, files, timeout) if files is not None else None


def check_baseline_identity(checks: list[dict], files: dict[str, str], timeout: float) -> str:
    return _digest({"checks": checks, "files": files, "timeout": timeout})


def candidate_fingerprints(root: Path, paths: list[str]) -> dict[str, str] | None:
    """Use comparable workspace-relative names across platforms."""
    if any(Path(path).anchor or ".." in Path(path).parts for path in paths):
        return None
    return file_fingerprints(root, [Path(path).as_posix() for path in paths])


def check_evidence_line(baseline: str | None, outcome: dict, candidate: dict[str, str] | None = None) -> str:
    checks = outcome["checks"]
    if not baseline or any(row["error"] for row in checks):
        return ""
    measurements = [{key: row[key] for key in ("name", "returncode", "stdout", "stderr")}
                    for row in checks]
    evidence: dict = {"baseline": baseline, "result": _digest(measurements),
                "failed": [row["name"] for row in checks if row["status"] != "pass"]}
    if candidate:
        evidence["candidate_files"] = candidate
    distances = [_distance(row) for row in checks]
    if all(value is not None for value in distances):
        evidence["distances"] = distances
    return PREFIX + json.dumps(evidence, ensure_ascii=False)


def _distance(row: dict) -> float | None:
    if row["status"] == "pass":
        return 0.0
    values = [line[len(DISTANCE_PREFIX):] for line in row["stdout"].splitlines()
              if line.startswith(DISTANCE_PREFIX)]
    if len(values) != 1:
        return None
    try:
        value = float(values[0])
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def read_check_evidence(result: str) -> dict | None:
    lines = result.split("\n", 2)
    if len(lines) < 2 or not lines[1].startswith(PREFIX):
        return None
    try:
        value = json.loads(lines[1][len(PREFIX):])
    except ValueError:
        return None
    if (isinstance(value, dict) and isinstance(value.get("baseline"), str)
            and isinstance(value.get("result"), str) and isinstance(value.get("failed"), list)
            and all(isinstance(item, str) for item in value["failed"])):
        distances = value.get("distances")
        if not isinstance(distances, list) or not distances or not all(
            type(item) in (float, int) and math.isfinite(item) and item >= 0 for item in distances
        ):
            value.pop("distances", None)
        return value
    return None
