"""Validated, fingerprinted inputs for single-worker evaluations."""
from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .check_specs import relative_check_path
from .primitives.worker_contract import EvalFixture


def digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def _relative(root: Path, value: Any, label: str) -> Path:
    if not isinstance(value, str) or not value.strip() or Path(value).is_absolute():
        raise ValueError(f"{label} must be a non-empty relative path")
    path = (root / value).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"{label} escapes the case directory")
    return path


def _files(root: Path) -> list[Path]:
    paths = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"evaluation inputs must not contain links outside the case: {path}")
        if "__pycache__" not in path.parts and path.is_file():
            paths.append(path)
    return paths


def _manifest(root: Path, files: list[Path]) -> dict[str, Any]:
    entries = [{"path": path.relative_to(root).as_posix(),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for path in files]
    return {"sha256": digest(entries), "files": entries}


@dataclass(frozen=True)
class EvaluationCase:
    fixture: EvalFixture
    path: Path
    seed: Path
    checks: list[dict[str, Any]]
    fingerprint: dict[str, Any]

    @property
    def root(self) -> Path:
        return self.path.parent


def load_case(path: Path | str) -> EvaluationCase:
    path = Path(path).resolve()
    if path.is_dir():
        path = path / "fixture.json"
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict) or set(raw) - {"id", "input", "expected", "tags", "metadata"}:
        raise ValueError(f"{path}: invalid EvalFixture fields")
    try:
        fixture = EvalFixture.from_dict(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{path}: {exc}") from exc
    if set(fixture.input) - {"task", "seed"}:
        raise ValueError("fixture.input only accepts task and seed")
    if not isinstance(fixture.input.get("task"), str) or not fixture.input["task"].strip():
        raise ValueError("fixture.input.task must be a non-empty string")
    seed = _relative(path.parent, fixture.input.get("seed"), "fixture.input.seed")
    if seed == path.parent or not seed.is_dir():
        raise ValueError("fixture.input.seed must name a child directory")
    allowed = {"checks", "worker_verdict", "runtime_limits", "required_check_runs", "report_artifacts", "tool_call_limits"}
    if unknown := set(fixture.expected) - allowed:
        raise ValueError(f"fixture.expected contains unknown fields: {', '.join(sorted(unknown))}")
    if "report_artifacts" in fixture.expected:
        paths = fixture.expected["report_artifacts"]
        if (not isinstance(paths, list)
                or any(not relative_check_path(path) or Path(path).as_posix() == "." for path in paths)
                or len({Path(path).as_posix() for path in paths}) != len(paths)):
            raise ValueError("report_artifacts must contain distinct relative paths")
    tool_limits = fixture.expected.get("tool_call_limits", {})
    if not isinstance(tool_limits, dict) or any(
        not name or name.strip() != name or type(limit) is not int or limit < 0
        for name, limit in tool_limits.items()
    ):
        raise ValueError("tool_call_limits must map tool names to nonnegative integers")
    required_runs = fixture.expected.get("required_check_runs", [])
    if not isinstance(required_runs, list):
        raise ValueError("required_check_runs must be an array of checks")
    for required in required_runs:
        if not isinstance(required, dict) or set(required) - {
            "script", "args", "cwd", "candidate_files", "expected_status",
        }:
            raise ValueError("required_check_runs only accepts script, args, cwd, candidate_files and expected_status")
        if required.get("expected_status", "pass") not in ("pass", "fail"):
            raise ValueError("required_check_runs.expected_status must be pass or fail")
        script = _relative(seed, required.get("script"), "required_check_runs.script")
        if not script.is_file() or script.suffix != ".py":
            raise ValueError("required_check_runs.script must be a Python file in the seed")
        if "cwd" in required and not _relative(seed, required["cwd"], "required_check_runs.cwd").is_dir():
            raise ValueError("required_check_runs.cwd must exist in the seed")
        if not isinstance(required.get("args", []), list) or any(
            not isinstance(arg, str) for arg in required.get("args", [])
        ):
            raise ValueError("required_check_runs.args must be an array of strings")
        candidates = required.get("candidate_files", [])
        if not isinstance(candidates, list):
            raise ValueError("required_check_runs.candidate_files must be an array of paths")
        for target in candidates:
            _relative(seed, target, "required_check_runs.candidate_files")
            if ".." in Path(target).parts:
                raise ValueError("required_check_runs.candidate_files cannot contain ..")
    limits = fixture.expected.get("runtime_limits", {})
    if (not isinstance(limits, dict) or set(limits) - {"rounds", "compactions"}
            or any(type(value) is not int or value < 0 for value in limits.values())):
        raise ValueError("runtime_limits requires nonnegative integer rounds or compactions")
    verdict = fixture.expected.get("worker_verdict", "PASS")
    if verdict not in {"PASS", "FAIL"}:
        raise ValueError("fixture.expected.worker_verdict must be PASS or FAIL")
    raw_checks = fixture.expected.get("checks")
    if not isinstance(raw_checks, list) or not raw_checks:
        raise ValueError("fixture.expected.checks must contain an independent checker")
    checks = []
    for check in raw_checks:
        if not isinstance(check, dict) or set(check) - {"name", "script", "args", "artifact"}:
            raise ValueError("fixture checks only accept name, script, args and artifact")
        if not isinstance(check.get("name"), str) or not check["name"].strip():
            raise ValueError("fixture check.name must be a non-empty string")
        script = _relative(path.parent, check.get("script"), "fixture check.script")
        if not script.is_file() or script.suffix != ".py" or script.is_relative_to(seed):
            raise ValueError("fixture checker must be a .py file outside the seed directory")
        args = check.get("args", [])
        if not isinstance(args, list) or any(not isinstance(arg, str) for arg in args):
            raise ValueError("fixture check.args must be a list of strings")
        item = {"name": check["name"], "script": str(script), "args": list(args)}
        if "artifact" in check:
            artifact = check["artifact"]
            if (not isinstance(artifact, str) or not artifact.strip() or artifact in {".", ".."}
                    or any(char in artifact for char in "/\\:\x00")):
                raise ValueError("fixture check.artifact must name one artifact with no directory")
            item["artifact"] = artifact
        checks.append(item)
    all_files = _files(path.parent)
    seed_manifest = _manifest(seed, [p for p in all_files if p.is_relative_to(seed)])
    checker_files = [p for p in all_files if not p.is_relative_to(seed)]
    bundle = _manifest(path.parent, checker_files)
    # Suite helpers are host-only and copied beside each frozen case. Hash them
    # too, so changing a shared checker implementation changes the condition.
    helpers = sorted(p for p in path.parent.parent.glob("*.py") if p.is_file())
    if any(p.is_symlink() for p in helpers):
        raise ValueError("evaluation suite helpers must not be symlinks")
    helper_manifest = _manifest(path.parent.parent, helpers)
    fingerprint = {
        "id": fixture.id, "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "seed": seed_manifest,
        "checks": [{"name": c["name"], "script": Path(c["script"]).relative_to(path.parent).as_posix(),
                    **({"artifact": c["artifact"]} if "artifact" in c else {}),
                    "args": c["args"], "sha256": hashlib.sha256(Path(c["script"]).read_bytes()).hexdigest()}
                   for c in checks],
        "checker_bundle": {"sha256": digest({"case": bundle, "helpers": helper_manifest}),
                           "case": bundle, "helpers": helper_manifest},
    }
    return EvaluationCase(fixture, path, seed, checks, fingerprint)


def freeze_case(case: EvaluationCase, destination: Path) -> EvaluationCase:
    """Keep grading inputs outside every worker's workspace and freeze bytes."""
    target = destination / "case"
    if target.is_relative_to(case.root):
        raise ValueError("evaluation output must not be inside a case directory")
    shutil.copytree(case.root, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for item in case.fingerprint["checker_bundle"]["helpers"]["files"]:
        helper = case.root.parent / item["path"]
        shutil.copy2(helper, destination / helper.name)
    frozen = load_case(target / case.path.name)
    # Re-reading detects source edits during snapshot creation; execution uses
    # only this frozen snapshot for every repeat.
    for key in ("sha256", "seed", "checks", "checker_bundle"):
        if frozen.fingerprint[key] != case.fingerprint[key]:
            raise ValueError(f"fixture changed while being copied: {case.path}")
    return EvaluationCase(frozen.fixture, frozen.path, frozen.seed, frozen.checks, case.fingerprint)


def verify_case(case: EvaluationCase) -> str | None:
    """Detect altered grading inputs before executing or trusting a checker."""
    try:
        actual = load_case(case.path).fingerprint
        for key in ("sha256", "seed", "checks", "checker_bundle"):
            if actual[key] != case.fingerprint[key]:
                return f"grading input integrity changed: {key}"
    except (OSError, ValueError, TypeError) as exc:
        return f"grading input integrity changed: {type(exc).__name__}: {exc}"
    return None
