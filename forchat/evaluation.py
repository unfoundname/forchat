"""Single-worker evaluation assembly; execution belongs exclusively to Runtime."""
from __future__ import annotations

import copy
import json
import math
import os
import shutil
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from urllib.parse import urlsplit

from .checks import run_python_checks
from .evaluation_artifacts import run_case_checks
from .evaluation_cases import (
    EvaluationCase,
    digest,
    freeze_case,
    load_case,
    verify_case,
    write_json,
)
from .evaluation_check_runs import grade_check_runs
from .evaluation_comparison import compare_checks, compare_evaluations, require_same_conditions
from .evaluation_evidence import accepted_report, delivery_checks, input_view, output_view
from .evaluation_fingerprints import implementation_fingerprint
from .policy import Policy
from .primitives import EvalResult, Evaluation, RunWorkspace
from .primitives.worker_catalog import WorkerCatalog, load_worker_catalog
from .project_working_directory import snapshot_worktree_factory
from .skills import package_skill_loader
from .workflows import Runtime, WorkflowDef
from .workflows.runtime_tool_specs import ToolSpecsMixin
from .workflows.workflow_gates import uses_implementation_worktrees
from .worktree import initialize_snapshot_repository


class _InputIntegrityError(ValueError):
    pass


def _workflow(worker_ref: Path | str, catalog: WorkerCatalog | None,
              external_tools: dict) -> WorkflowDef:
    reference = Path(worker_ref)
    if reference.exists():
        folder = reference if reference.is_dir() else reference.parent
        if not (folder / "worker.json").is_file():
            raise ValueError("worker_ref must name a catalog entry or worker.json directory")
        catalog = load_worker_catalog(folder.parent)
        name = str(json.loads((folder / "worker.json").read_text(encoding="utf-8")).get("name", folder.name))
    else:
        name = str(worker_ref)
        catalog = catalog if catalog is not None else load_worker_catalog()
    spec = catalog.get(name)
    if spec is None:
        raise ValueError(f"worker not found: {name}; available: {catalog.names()}")
    if spec.get("can_spawn") or spec.get("min_children", 0):
        raise ValueError("single-worker evaluation requires a leaf without can_spawn or min_children")
    hook_map = spec.get("hooks") or {}
    if isinstance(hook_map, dict) and any(
        isinstance(entry, dict) and "spawn" in entry
        for entries in hook_map.values() if isinstance(entries, list) for entry in entries
    ):
        raise ValueError("single-worker evaluation requires a leaf without spawning hooks")
    return _isolated_workflow(name, {"use": name}, catalog.root, external_tools, catalog)


def _isolated_workflow(name, spec, base_dir, external_tools, catalog=None):
    return WorkflowDef.from_dict({
        "name": "worker-evaluation", "version": 1, "entry": name,
        "limits": {"max_concurrent": 1, "max_depth": 0, "max_workers": 1,
                   "max_total_workers": 1, "shared_workspace": True,
                   "max_wall_seconds": 180, "max_total_hard_tokens": 1_000_000},
        "workers": {name: spec},
    }, base_dir=base_dir, known_tools=set(external_tools), worker_catalog=catalog)


def isolate_workflow_worker(workflow: WorkflowDef, name: str, external_tools: dict) -> WorkflowDef:
    """Keep the resolved worker configuration; exercise spawning hooks in the team case."""
    config = workflow.to_dict()["workers"][name]
    if config.get("can_spawn") or config.get("min_children"):
        raise ValueError(f"{name} needs a team case")
    config["hooks"] = {phase: [entry for entry in entries if "spawn" not in entry]
                       for phase, entries in config.get("hooks", {}).items()}
    return _isolated_workflow(name, config, workflow.base_dir, external_tools)


def _provider_fingerprint(provider: Any, model: str) -> dict[str, Any]:
    chain = []
    seen = set()
    while provider is not None and id(provider) not in seen:
        seen.add(id(provider))
        if model == "fake":
            from .providers.deepseek import DeepSeekProvider

            if isinstance(provider, DeepSeekProvider):
                raise ValueError("DeepSeek evaluations reject model='fake'; choose a real model or inject FakeProvider")
        settings = {}
        for key in ("max_tokens", "thinking", "request_timeout", "temperature", "top_p",
                    "seed", "attempts", "backoff", "delay"):
            value = getattr(provider, key, None)
            if value is None or isinstance(value, (str, int, float, bool)):
                settings[key] = value
        endpoint = getattr(provider, "base_url", None)
        if isinstance(endpoint, str):
            settings["endpoint_sha256"] = digest(endpoint)
            settings["endpoint_host"] = urlsplit(endpoint).hostname
        chain.append({"class": f"{type(provider).__module__}.{type(provider).__qualname__}",
                      "name": getattr(provider, "name", type(provider).__name__), "settings": settings})
        provider = getattr(provider, "inner", None)
    return {"model": model, "chain": chain,
            "evidence_scope": "offline_runner_validation" if any(x["name"] == "fake" for x in chain)
            else "worker_evaluation", "unavailable_parameters": "null means not exposed by provider"}


def _attempt(case: EvaluationCase, repeat: int, directory: Path, workflow: WorkflowDef,
             provider: Any, model: str, external_tools: dict, skill_loader: Callable,
             guard: Callable | None, pricing: Any, runtime_factory: Callable,
             timeout_seconds: float, fingerprints: dict) -> dict[str, Any]:
    started = time.perf_counter()
    workspace_path = directory / "workspace"
    run_dir = directory / "run"
    result: dict[str, Any] = {
        "fixture_id": case.fixture.id, "repeat": repeat, "run_dir": str(run_dir),
        "workspace": str(workspace_path), "fingerprints": fingerprints,
    }
    runtime = None
    worker = None
    events: list[dict] = []
    error = None
    outcome = None
    before = {"status": "fail", "checks": []}
    inputs = None
    try:
        problem = verify_case(case)
        if problem:
            raise _InputIntegrityError(problem)
        inputs = input_view(case)
        baseline_path = directory / "before"
        shutil.copytree(case.seed, baseline_path)
        before = run_case_checks(case.checks, baseline_path, timeout_seconds, case.root, run_python_checks)
        if any(item["error"] for item in before["checks"]):
            raise RuntimeError("baseline checker could not execute")
        problem = verify_case(case)
        if problem:
            raise _InputIntegrityError(problem)
        shutil.copytree(case.seed, workspace_path)
        workspace = RunWorkspace.at(workspace_path)
        policy = Policy(workspace.root)

        def check(tool, arguments, scope=()):
            problem = policy.check(tool, arguments, scope)
            return problem or (guard(tool, arguments, scope) if guard is not None else None)

        definition = WorkflowDef.from_dict(workflow.to_dict(), base_dir=workflow.base_dir,
                                          known_tools=set(external_tools))
        write_json(directory / "resolved-workflow.json", definition.to_dict())
        options = {}
        if uses_implementation_worktrees(definition):
            # Only the per-attempt copy becomes a repository. Every repeat gets a
            # fresh integration branch, just like a project started from a snapshot.
            initialize_snapshot_repository(workspace.root)
            options["worktree_factory"] = snapshot_worktree_factory(definition,workspace.root,seeded=True)
        runtime = runtime_factory(
            definition, provider, run_dir, model=model, external_tools=external_tools,
            skill_loader=skill_loader, guard=check, pricing=pricing, workspace=workspace,
            restore=False, **options,
        )
        worker = runtime.start(case.fixture.input["task"], template=definition.entry)
    except _InputIntegrityError as exc:
        outcome, error = "failed", str(exc)
    except KeyboardInterrupt:
        outcome, error = "interrupted", "evaluation interrupted"
    except Exception as exc:  # one fixture must not prevent later fixtures running
        outcome, error = "environment_error", f"{type(exc).__name__}: {exc}"
    finally:
        if runtime is not None:
            events = runtime.log.read()
            if worker is None and runtime.workers:
                worker = next(iter(runtime.workers.values()))
            runtime.release_secrets()

    report = worker.report.to_dict() if worker is not None and worker.report is not None else None
    worker_status = worker.status if worker is not None else None
    accepted = worker is not None and accepted_report(events, worker.id)
    worker_errors = [e.get("error", "worker error") for e in events if e.get("type") == "worker_error"]
    provider_blocked = any("Error code: 402" in str(error) for error in worker_errors)
    done = next((e for e in reversed(events) if e.get("type") == "worker_done"), {})
    if outcome is None and (worker_status in {"killed", "interrupted"}
                            or done.get("reason") in {"wall_clock", "budget_hard"}):
        outcome, error = "interrupted", str(done.get("reason") or worker_status)
    if outcome is None and worker_errors and not (accepted and done.get("reason") == "stop"):
        outcome, error = "environment_error", "; ".join(str(value) for value in worker_errors)
    checks = {"status": "fail", "checks": []}
    integrity_problem = verify_case(case)
    if integrity_problem:
        outcome, error = "failed", integrity_problem
        checks["skipped_reason"] = integrity_problem
    elif workspace_path.is_dir():
        try:
            checks = run_case_checks(case.checks, workspace_path, timeout_seconds, case.root, run_python_checks,
                                     run_dir=run_dir, events=events, worker_id=worker.id if worker else None,
                                     delivery=worker.delivery if worker else None)
        except KeyboardInterrupt:
            outcome, error = "interrupted", "evaluation interrupted"
        except Exception as exc:
            outcome, error = "environment_error", f"checker: {type(exc).__name__}: {exc}"
        integrity_problem = verify_case(case)
        if integrity_problem:
            outcome, error = "failed", integrity_problem
    check_errors = [check["error"] for check in checks["checks"] if check.get("error")]
    if outcome is None and check_errors:
        outcome, error = "environment_error", "; ".join(check_errors)
    expected_verdict = case.fixture.expected.get("worker_verdict", "PASS")
    actual_verdict = report.get("verdict") if report else None
    report_matches = accepted and actual_verdict == expected_verdict
    # A deliberately honest FAIL report can pass an evaluator. An automatic
    # fallback, budget stop or provider failure cannot substitute for it.
    expected_status = "done" if expected_verdict == "PASS" else "failed"
    completed = done.get("reason") == "stop" and report_matches and worker_status == expected_status
    measurements = {"rounds": sum(e["type"] == "round_start" for e in events),
                    "compactions": sum(e["type"] == "context_compacted" for e in events),
                    "compaction_seconds": sum(e.get("seconds", 0) for e in events
                                              if e["type"] == "context_compacted")}
    limits = [{"name": f"runtime.{key}", "limit": limit, "observed": measurements[key],
               "status": "pass" if measurements[key] <= limit else "fail"}
              for key, limit in sorted(case.fixture.expected.get("runtime_limits", {}).items())]
    required_runs = case.fixture.expected.get("required_check_runs", [])
    if required_runs:
        trace = runtime.log.iter_events("tools") if runtime is not None else ()
        limits.extend(grade_check_runs(required_runs, case.seed, workspace_path, trace, worker.id if worker else None))
    limits.extend(delivery_checks(case.fixture.expected, report if accepted else None, events, worker.id if worker else None))
    if outcome is None:
        passed = completed and checks["status"] == "pass" and all(
            item["status"] == "pass" for item in limits
        )
        outcome = "passed" if passed else "failed"
    verdict = "pass" if outcome == "passed" else ("skip" if outcome in {"interrupted", "environment_error"} else "fail")
    result.update({
        "outcome": outcome, "worker": {"id": worker.id if worker else None, "status": worker_status,
                                       "report": report, "accepted_report": accepted,
                                       "delivery": worker.delivery if worker else None,
                                       "end_reason": done.get("reason")},
        "before_checks": before, "checks": checks,
        "provider_blocked": provider_blocked,
        "change": compare_checks(before, checks),
        "expected_worker_verdict": expected_verdict,
        "runtime": measurements, "runtime_checks": limits,
        "input": inputs,
        "files": output_view(case, workspace_path, run_dir / "artifacts"),
        "grading_input_integrity": "changed" if integrity_problem else "verified",
        "wall_seconds": time.perf_counter() - started,
        "evaluation": EvalResult(
            fixture_id=case.fixture.id, score=float(outcome == "passed"), verdict=verdict,
            evidence=tuple(str(c["script"]) for c in checks["checks"]), error=error,
            metrics={"outcome": outcome, "checks_passed": sum(c.get("status") == "pass" for c in checks["checks"]),
                     "checks_total": len(case.checks), "worker_report_matches": bool(report_matches),
                     "tokens": runtime.total_tokens if runtime is not None else 0,
                     "cost_usd": runtime.total_cost_usd if runtime is not None and pricing is not None else None},
        ).to_dict(),
    })
    write_json(directory / "result.json", result)
    return result


def evaluate_worker(worker_ref: Path | str, case_paths, *, repeats: int = 1,
                    output_dir: Path | str, provider: Any, model: str,
                    external_tools: dict | None = None, skill_loader: Callable | None = None,
                    guard: Callable | None = None, pricing: Any = None,
                    catalog: WorkerCatalog | None = None, runtime_factory: Callable = Runtime,
                    timeout_seconds: float = 60, baseline: dict | None = None) -> dict[str, Any]:
    """Evaluate an existing leaf template against frozen, independently checked cases."""
    if external_tools is None or skill_loader is None:
        from .tool_bridge import build, build_skill_loader

        external_tools = build() if external_tools is None else external_tools
        skill_loader = build_skill_loader() if skill_loader is None else skill_loader
    workflow = _workflow(worker_ref, catalog, external_tools)
    return evaluate_definition(workflow, case_paths, subject=f"worker:{workflow.entry}",
                               reference=str(worker_ref), repeats=repeats, output_dir=output_dir,
                               provider=provider, model=model, external_tools=external_tools,
                               skill_loader=skill_loader, guard=guard, pricing=pricing,
                               runtime_factory=runtime_factory, timeout_seconds=timeout_seconds,
                               baseline=baseline)


def evaluate_definition(workflow: WorkflowDef, case_paths, *, subject: str, reference: str,
                        output_dir: Path | str, provider: Any, model: str, external_tools: dict,
                        skill_loader: Callable, repeats: int = 1, guard: Callable | None = None,
                        pricing: Any = None, runtime_factory: Callable = Runtime,
                        timeout_seconds: float = 60, baseline: dict | None = None) -> dict[str, Any]:
    """Evaluate an already resolved single-worker or whole-workflow definition."""
    if isinstance(repeats, bool) or not isinstance(repeats, int) or repeats < 1:
        raise ValueError("repeats must be a positive integer")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("model must be a non-empty string")
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
        raise ValueError("timeout_seconds must be positive")
    provider_fingerprint = _provider_fingerprint(provider, model)
    loader = package_skill_loader(workflow.base_dir, skill_loader)
    skills = {name: loader(name) for template in workflow.workers.values() for name in template.skills}
    if any(body is None for body in skills.values()):
        raise ValueError("worker references unavailable skills")
    specs = SimpleNamespace(wf=workflow, external=external_tools, worktree_factory=None)
    tool_specs = {name: ToolSpecsMixin._tool_specs(specs, template)
                  for name, template in workflow.workers.items()}
    effective_tools = sorted({spec["function"]["name"] for group in tool_specs.values() for spec in group})
    resolved = {"template": workflow.to_dict()["workers"][workflow.entry],
                "workflow": workflow.to_dict(),
                "skills": skills, "tool_specs": copy.deepcopy(tool_specs),
                "evaluation_limits": dict(workflow.limits)}
    worker_fingerprint = {"sha256": digest(resolved), "resolved": resolved}
    paths = [case_paths] if isinstance(case_paths, (str, Path)) else list(case_paths)
    cases = [path if isinstance(path, EvaluationCase) else load_case(path) for path in paths]
    if not cases:
        raise ValueError("at least one evaluation case is required")
    if len({case.fixture.id for case in cases}) != len(cases):
        raise ValueError("evaluation fixture ids must be unique")
    total = len(cases) * repeats
    fingerprints = {"worker": worker_fingerprint, "provider": provider_fingerprint,
                    "conditions": {"checker_timeout": timeout_seconds, "environment": {
                        key: os.environ.get(key) for key in (
                            "FORCHAT_CONTEXT_MESSAGES", "FORCHAT_CONTEXT_CHARS", "FORCHAT_CONTEXT_TOKENS",
                            "FORCHAT_RESERVE_TOKENS", "FORCHAT_KEEP_RECENT_TOKENS", "FORCHAT_COMPACT_LLM",
                            "FORCHAT_MAX_IMAGES", "FORCHAT_VISION", "FORCHAT_SANDBOX",
                        )
                    }},
                    "cases": [case.fingerprint for case in cases]}
    if baseline is not None:
        require_same_conditions(baseline, {"worker_template": workflow.entry, "total": total,
                                           "fingerprints": fingerprints})
    session = Path(output_dir).resolve() / f"eval-{uuid.uuid4().hex[:12]}"
    if any(session.is_relative_to(case.root) for case in cases):
        raise ValueError("evaluation output must not be inside a case directory")
    started = time.perf_counter()
    cases = [freeze_case(case, session / "inputs" / f"case-{index:03d}")
             for index, case in enumerate(cases, 1)]
    fingerprints["implementation"] = implementation_fingerprint(external_tools, effective_tools)
    write_json(session / "conditions.json", fingerprints)
    attempts = []
    cancelled = False
    for case_index, case in enumerate(cases, 1):
        for repeat in range(1, repeats + 1):
            attempt = _attempt(
                case, repeat, session / f"case-{case_index:03d}" / f"repeat-{repeat:03d}",
                workflow, provider, model, external_tools, skills.get, guard, pricing,
                runtime_factory, timeout_seconds,
                {"worker": worker_fingerprint, "provider": fingerprints["provider"],
                 "implementation": fingerprints["implementation"], "case": case.fingerprint},
            )
            attempts.append(attempt)
            cancelled = (attempt["evaluation"].get("error") == "evaluation interrupted"
                         or attempt["provider_blocked"])
            if cancelled:
                break
        if cancelled:
            break
    counts = {name: sum(attempt["outcome"] == name for attempt in attempts)
              for name in ("passed", "failed", "interrupted", "environment_error")}
    summary = {
        "worker_ref": reference, "worker_template": workflow.entry, "model": model,
        "total": total, "attempted": len(attempts), "not_run": total - len(attempts),
        "passed": counts["passed"], "failed": counts["failed"], "interrupted": counts["interrupted"],
        "environment_errors": counts["environment_error"], "success_rate": counts["passed"] / total,
        "wall_seconds": time.perf_counter() - started, "output_dir": str(session),
        "summary_path": str(session / "summary.json"), "fingerprints": fingerprints, "attempts": attempts,
        "evidence_scope": fingerprints["provider"]["evidence_scope"],
        "isolation": {"workspace": "separate directory with Policy argument guard",
                      "grading_inputs": "integrity checked before execution and before/after grading",
                      "os_sandbox": "not requested; filesystem separation is not an OS security boundary"},
    }
    summary["evaluation"] = Evaluation(
        subject=subject, score=summary["success_rate"],
        verdict="pass" if summary["passed"] == summary["total"] else "fail",
        evaluator="forchat.evaluation",
        evidence=tuple(str(Path(attempt["run_dir"]).parent / "result.json") for attempt in attempts),
        metrics={key: summary[key] for key in (
            "total", "attempted", "not_run", "passed", "failed", "interrupted",
            "environment_errors", "wall_seconds",
        )},
    ).to_dict()
    summary = json.loads(json.dumps(summary, ensure_ascii=False))
    if baseline is not None:
        summary["comparison"] = compare_evaluations(baseline, summary)
    write_json(session / "summary.json", summary)
    return summary


def format_summary(summary: dict[str, Any]) -> str:
    comparison = summary.get("comparison")
    return (f"worker eval: {summary['passed']}/{summary['total']} passed "
            f"({summary['success_rate']:.1%}); failed={summary['failed']}, "
            f"interrupted={summary['interrupted']}, environment_errors={summary['environment_errors']}; "
            f"wall={summary['wall_seconds']:.3f}s"
            f"{'; comparison=' + comparison['status'] if comparison else ''}\n{summary['summary_path']}")
