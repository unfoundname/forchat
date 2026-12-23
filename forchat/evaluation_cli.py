"""CLI adapter for the single-worker evaluation API."""
from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Callable

from .app_paths import app_runs_dir
from .evaluation import (
    evaluate_definition,
    evaluate_worker,
    format_summary,
    isolate_workflow_worker,
)
from .run_definition import load_definition
from .tool_bridge import build_skill_loader, cli_tools


def load_baseline(path: Path | None) -> dict | None:
    if path is None:
        return None
    baseline = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(baseline, dict):
        raise ValueError("baseline must be a validation or evaluation report object")
    return baseline


def make_provider():
    from .provider_selection import model_binding
    from .settings_store import SettingsStore

    SettingsStore()
    provider = model_binding()
    return provider, provider.default_model


def _cases(values: list[str]) -> list[Path]:
    paths = []
    for value in values:
        path = Path(value).resolve()
        if path.is_dir() and not (path / "fixture.json").is_file():
            found = sorted(path.rglob("fixture.json"))
            if not found:
                raise ValueError(f"no fixture.json cases found: {path}")
            paths.extend(found)
        else:
            paths.append(path / "fixture.json" if path.is_dir() else path)
    return list(dict.fromkeys(paths))


def handle_evaluation(args: list[str], *, provider_factory: Callable[[], Any] | None = None,
                      external_tools: dict | None = None, skill_loader: Callable | None = None,
                      catalog: Any = None, pricing: Any = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m forchat --eval-worker",
                                     description="Evaluate one existing leaf worker with independent checks.")
    parser.add_argument("worker_ref", help="catalog name, worker directory or worker.json")
    parser.add_argument("--workflow", type=Path,
                        help="use the named template resolved from this draft workflow.json")
    parser.add_argument("--case", action="append", required=True, dest="cases",
                        help="fixture file, case directory or suite directory; repeatable")
    parser.add_argument("--repeat", type=int, default=1, dest="repeats")
    parser.add_argument("--output", type=Path, default=app_runs_dir() / "evaluations",
                        help="host-only evaluation output root")
    parser.add_argument("--model", default=None)
    parser.add_argument("--baseline", type=Path, help="prior summary.json with the same cases and provider")
    parser.add_argument("--check-timeout", type=float, default=60,
                        help="seconds per independent checker; worker retains its own budget")
    try:
        options = parser.parse_args(args)
    except SystemExit as exc:
        return int(exc.code)
    try:
        cases = _cases(options.cases)
        if provider_factory is None:
            provider, default_model = make_provider()
        else:
            provider = provider_factory()
            default_model = getattr(provider, "default_model", "fake")
        if pricing is None:
            from .pricing import Pricing

            loaded = Pricing.load()
            pricing = loaded if loaded.known() else None
        conditions = dict(
            repeats=options.repeats, output_dir=options.output,
            provider=provider, model=options.model or os.environ.get("FORCHAT_MODEL") or default_model,
            pricing=pricing, timeout_seconds=options.check_timeout,
            baseline=load_baseline(options.baseline),
        )
        if skill_loader is None:
            skill_loader = build_skill_loader()
        tool_context = cli_tools() if external_tools is None else nullcontext(external_tools)
        with tool_context as available_tools:
            if options.workflow:
                definition = load_definition(options.workflow, known_tools=set(available_tools),
                                             worker_catalog=catalog)
                name = options.worker_ref
                if name not in definition.workers:
                    raise ValueError(f"template {name!r} does not exist in {options.workflow}")
                summary = evaluate_definition(
                    isolate_workflow_worker(definition, name, available_tools), cases,
                    subject=f"worker:{name}", reference=str(options.workflow),
                    external_tools=available_tools, skill_loader=skill_loader, **conditions,
                )
            else:
                summary = evaluate_worker(options.worker_ref, cases, external_tools=available_tools,
                                          skill_loader=skill_loader, catalog=catalog, **conditions)
    except (OSError, ValueError, TypeError, RuntimeError, KeyError) as exc:
        print(f"worker eval: {exc}", file=sys.stderr)
        return 2
    print(format_summary(summary))
    if summary["evidence_scope"] == "offline_runner_validation":
        print("Evidence: offline runner validation; this does not measure model capability.")
    if any(attempt["evaluation"].get("error") == "evaluation interrupted" for attempt in summary["attempts"]):
        return 130
    if options.baseline and summary["comparison"]["status"] != "improved":
        return 1
    return 0 if summary["passed"] == summary["total"] else 1
