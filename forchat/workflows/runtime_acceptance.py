"""Freeze workflow-owned acceptance parameters before any worker can edit inputs."""
from __future__ import annotations

import json
from pathlib import Path

from ..atomic_file import write_atomic_text
from ..check_evidence import required_check_key
from ..check_specs import read_check_scope_input
from ..primitives.check_receipt import scope_baseline


def omit_empty_annotations(case):
    """Ignore blank metadata without changing a required field or accepting unknown constraints."""
    if not isinstance(case, dict):
        return case
    return {key: value for key, value in case.items()
            if not (key in ("required_image", "note") and isinstance(value, str) and not value.strip())}


def normalize_observation(case):
    case = omit_empty_annotations(case)
    if (isinstance(case, dict) and isinstance(case.get("observation"), str) and case["observation"].strip()
            and isinstance(case.get("observation_detail"), str)):
        case = dict(case)
        if detail := case.pop("observation_detail").strip():
            case["observation"] += "\n" + detail
    return case


def freeze_check_scopes(workflow, workspace, run_dir: Path) -> dict:
    sources = {name: tpl.check_scope_source for name, tpl in workflow.workers.items()
               if tpl.check_scope_source is not None}
    if not sources or workspace is None:
        return {}
    snapshot = run_dir / "check-scopes.json"
    try:
        frozen = json.loads(snapshot.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if (run_dir / "events.jsonl").stat().st_size > 0:
            return {}
    except (OSError, ValueError):
        return {}
    else:
        return frozen if isinstance(frozen, dict) else {}

    root = Path(workspace.root).resolve()
    source_keys = {name: (source["path"], source["key"], source.get("sha256")) for name, source in sources.items()}
    by_source = {source: _freeze_scope(root, *source) for source in set(source_keys.values())}
    frozen = {name: by_source[source] for name, source in source_keys.items()}
    write_atomic_text(snapshot, json.dumps(frozen, ensure_ascii=False))
    return frozen


def _freeze_scope(root: Path, path: str, key: str, expected_sha256: str | None) -> dict:
    try:
        scope, fingerprint = read_check_scope_input(root, path, key, expected_sha256=expected_sha256)
    except ValueError as exc:
        return {"problem": str(exc)}
    if not (baseline := scope_baseline(root, scope)):
        return {"problem": f"{path} 声明的检查脚本或基准文件不可用"}
    return {"scope": scope, "baseline": baseline, "source_sha256": fingerprint}


def frozen_check_states(scope: dict) -> list[dict]:
    cases = []
    for check in scope["checks"]:
        script, cwd, arguments = required_check_key(check)
        operation = json.dumps({"script": script, "cwd": cwd, "args": arguments}, ensure_ascii=False)
        cases.append({"name": check.get("name") or script, "setup": f"使用 run_checks({{}}) 执行冻结检查 {operation}",
                      "expected": "本项脚本退出码为 0，且记入同一候选的通过检查回执。"})
    return cases


def fixed_dispatch_preflight(template, parent, fixed, preflight):
    binding = {**(preflight or {}), "check_scope_baseline": fixed["baseline"]}
    if parent is None and template.dispatch_acceptance == "states" and template.require_checks:
        binding.setdefault("acceptance_cases", frozen_check_states(fixed["scope"]))
    return binding
