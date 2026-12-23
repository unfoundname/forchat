"""Stage workflow validation through isolated workers and then a team case."""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path

from .app_paths import app_runs_dir
from .evaluation import evaluate_definition, isolate_workflow_worker
from .evaluation_cases import load_case, write_json
from .evaluation_cli import load_baseline, make_provider
from .evaluation_comparison import case_conditions
from .run_definition import load_definition
from .tool_bridge import build_skill_loader, cli_tools
from .workflow_package import load_from_dir
from .workflows import WorkflowDef


def standalone_workers(workflow):
    return {name for name, tpl in workflow.workers.items()
            if not tpl.can_spawn and not tpl.min_children and not tpl.require_check_receipt}


def load_validation_plan(plan, workflow, *, allowed_roots=None):
    plan = Path(plan).resolve()
    spec = json.loads(plan.read_text(encoding="utf-8-sig"))
    if not isinstance(spec, dict) or set(spec) != {"workers", "integration"}:
        raise ValueError("validation plan requires workers and integration")
    leaves = standalone_workers(workflow)
    if not isinstance(spec["workers"], dict) or leaves != set(spec["workers"]):
        raise ValueError(f"validation plan must cover these standalone templates: {sorted(leaves)}")

    def cases(paths):
        if not isinstance(paths, list) or not paths or any(not isinstance(path, str) for path in paths):
            raise ValueError("each validation stage requires a nonempty array of fixture paths")
        result = [(plan.parent / path).resolve() for path in paths]
        if allowed_roots is not None and any(
            not any(path.is_relative_to(root) for root in allowed_roots) for path in result
        ):
            raise ValueError("case path must belong to this workflow package or the case library")
        loaded = [load_case(path) for path in result]
        if len({case.fixture.id for case in loaded}) != len(loaded):
            raise ValueError("duplicate fixture IDs in validation stage")
        return loaded

    return {name: cases(spec["workers"][name]) for name in sorted(leaves)}, cases(spec["integration"])


def validate_workflow(package, plan, *, output, provider, model, external_tools,
                      skill_loader, baseline=None, timeout_seconds=60, known_definition=None,
                      allowed_case_roots=None, on_stage=None, session_dir=None, guard=None):
    package, plan = Path(package).resolve(), Path(plan).resolve()
    metadata = load_from_dir(package)
    if metadata is None:
        # Legacy built-ins have a workflow.json but no catalog manifest.
        metadata = {"id": package.name, "version": "legacy", "entry": "workflow.json"}
    workflow = known_definition or load_definition(package / metadata["entry"],
                                                  known_tools=set(external_tools))
    worker_cases, team_cases = load_validation_plan(plan, workflow, allowed_roots=allowed_case_roots)
    units = [(name, isolate_workflow_worker(workflow, name, external_tools), cases)
             for name, cases in worker_cases.items()]
    conditions = {
        "workers": {name: case_conditions([case.fingerprint for case in group]) for name, _, group in units},
        "integration": case_conditions([case.fingerprint for case in team_cases]),
    }
    if baseline is not None and (baseline["workflow_id"] != metadata["id"]
                                 or set(baseline["workers"]) != set(worker_cases)
                                 or baseline["condition_cases"] != conditions):
        raise ValueError("repair baseline requires the same workflow identity and frozen validation cases")

    # A validation case is small and bounded even if the production workflow
    # gives its workers much larger budgets.
    bounded = workflow.to_dict()
    limits = bounded["limits"]
    limits["max_wall_seconds"] = min(limits.get("max_wall_seconds") or 180, 180)
    limits["max_total_hard_tokens"] = min(limits.get("max_total_hard_tokens") or 1_000_000, 1_000_000)
    integration = WorkflowDef.from_dict(bounded, base_dir=workflow.base_dir,
                                        known_tools=set(external_tools))
    session = (Path(session_dir).resolve() if session_dir is not None
               else Path(output).resolve() / f"workflow-{uuid.uuid4().hex[:12]}")
    result_path = session / "validation.json"
    result = {"workflow_id": metadata["id"], "version": metadata["version"],
              "plan": str(plan), "workers": {}, "integration": None, "status": "running",
              "condition_cases": conditions,
              "baseline": baseline["result_path"] if baseline else None, "result_path": str(result_path)}

    def run(definition, paths, subject, previous):
        return evaluate_definition(definition, paths, subject=subject, reference=str(package),
                                   output_dir=session, provider=provider, model=model,
                                   external_tools=external_tools, skill_loader=skill_loader,
                                   timeout_seconds=timeout_seconds, baseline=previous, guard=guard)

    def passed(row):
        comparison = row.get("comparison", {}).get("status")
        return row["passed"] == row["total"] and comparison not in {"regressed", "inconclusive"}

    try:
        for name, definition, paths in units:
            if on_stage:
                on_stage(name)
            previous = baseline["workers"][name] if baseline else None
            result["workers"][name] = row = run(definition, paths, f"worker:{name}", previous)
            write_json(result_path, result)
            if any(a["evaluation"].get("error") == "evaluation interrupted" for a in row["attempts"]):
                result.update(status="interrupted", blocked_at=f"worker:{name}")
                return result
            if any(a["provider_blocked"] for a in row["attempts"]):
                result.update(status="environment_error", blocked_at=f"worker:{name}")
                return result
        blocked = [name for name, row in result["workers"].items() if not passed(row)]
        if blocked:
            result.update(status="worker_failed", blocked_at=blocked)
            return result
        if on_stage:
            on_stage("integration")
        team = run(integration, team_cases, f"workflow:{metadata['id']}",
                   baseline["integration"] if baseline else None)
        result["integration"] = team
        if any(a["evaluation"].get("error") == "evaluation interrupted" for a in team["attempts"]):
            result["status"] = "interrupted"
        elif not passed(team):
            result["status"] = "integration_failed"
        elif baseline and baseline["integration"] is not None and not any(
            row.get("comparison", {}).get("status") == "improved"
            for row in [*result["workers"].values(), team]
        ):
            result["status"] = "no_progress"
        else:
            result["status"] = "passed"
    except (ValueError, OSError, RuntimeError, KeyError) as exc:
        result.update(status="validation_error", error=str(exc))
    finally:
        write_json(result_path, result)
    return result


def handle_workflow_validation(argv):
    parser = argparse.ArgumentParser(prog="python -m forchat --validate-workflow")
    parser.add_argument("package", type=Path)
    parser.add_argument("--plan", type=Path, help="defaults to validation.plan.json in the package")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output", type=Path, default=app_runs_dir() / "evaluations")
    parser.add_argument("--model")
    args = parser.parse_args(argv)
    try:
        provider, default_model = make_provider()
        with cli_tools() as external_tools:
            result = validate_workflow(
                args.package, args.plan or args.package / "validation.plan.json", output=args.output, provider=provider,
                model=args.model or os.environ.get("FORCHAT_MODEL") or default_model,
                external_tools=external_tools, skill_loader=build_skill_loader(),
                baseline=load_baseline(args.baseline),
            )
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print(f"workflow validation: {exc}", file=sys.stderr)
        return 2
    print(f"workflow validation: {result['status']}\n{result['result_path']}")
    return 0 if result["status"] == "passed" else 130 if result["status"] == "interrupted" else 1
