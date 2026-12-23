"""Desktop workflow evaluation jobs backed by the shared evaluator."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from .evaluation import evaluate_definition, isolate_workflow_worker
from .evaluation_cases import load_case, write_json
from .evaluation_evidence import input_view
from .policy import Policy
from .primitives.worker_catalog import load_worker_catalog
from .run_definition import load_definition
from .tool_bridge import build, build_skill_loader
from .workflow_registry import ROOT
from .workflow_validation import load_validation_plan, standalone_workers, validate_workflow
from .workflows import WorkflowDef
from .workflows.definition import BUILTIN_TOOLS

CASE_LIBRARY = ROOT / "examples" / "worker-evals"
JOB_ID = re.compile(r"^[0-9a-f]{20}$")


class WorkflowLab:
    def __init__(self, manager, library=CASE_LIBRARY):
        self.manager = manager
        self.root = manager.runs_root / "_workflow-evaluations"
        self.library = Path(library).resolve()
        self._lock = threading.Lock()
        self._io_lock = threading.Lock()
        self._active: str | None = None

    def _tools(self):
        factory = self.manager.external_tools_factory or build
        return factory()

    def library_cases(self):
        return [load_case(path) for path in sorted(self.library.glob("*/fixture.json"))]

    def reusable(self):
        catalog = load_worker_catalog()
        cases = {}
        for case in self.library_cases():
            name = case.fixture.metadata.get("suggested_worker")
            if name:
                cases.setdefault(name, []).append(case.fixture.id)
        return [{**catalog.summary(name), "cases": cases.get(name, [])} for name in catalog.names()]

    def _definition(self, item, external):
        folder = Path(item["path"]).resolve()
        source = (folder / item["entry"]).resolve()
        if not source.is_relative_to(folder):
            raise ValueError("workflow entry is outside its package")
        catalog = load_worker_catalog()
        declared_mcp = {tool for name in catalog.names() for tool in catalog.mcp_tools(name)}
        return load_definition(source, known_tools=set(external) | declared_mcp,
                               worker_catalog=catalog)

    @staticmethod
    def _missing(template, external):
        available = BUILTIN_TOOLS | set(external)
        return sorted(set(template.tools) - available)

    def _plan(self, item, workflow):
        package = Path(item["path"]).resolve()
        plan = (package / "validation.plan.json").resolve()
        if not plan.is_relative_to(package):
            raise ValueError("validation plan is outside its package")
        return plan, load_validation_plan(plan, workflow, allowed_roots=(package, self.library))

    def _inventory(self, item, workflow):
        error = None
        try:
            _, (configured, integration) = self._plan(item, workflow)
        except (OSError, ValueError) as exc:
            configured, integration = {}, []
            error = "缺少 validation.plan.json" if isinstance(exc, FileNotFoundError) else str(exc)
        library = self.library_cases()
        definition = json.loads((Path(item["path"]) / item["entry"]).read_text(encoding="utf-8"))
        cases = {}
        for name in sorted(standalone_workers(workflow)):
            # A package-local role with its own fixtures is not a catalogue worker
            # of the same name. Keep the name fallback for unconfigured packages.
            reference = definition["workers"][name].get("use", name if name not in configured else None)
            choices = {case.fixture.id: case for case in library
                       if reference and case.fixture.metadata.get("suggested_worker") == reference}
            choices.update({case.fixture.id: case for case in configured.get(name, [])})
            cases[name] = choices
        return cases, integration, error

    def info(self, item):
        external = self._tools()
        definition = self._definition(item, external)
        cases, integration, error = self._inventory(item, definition)
        missing = {name: self._missing(template, external) for name, template in definition.workers.items()}
        if error is None and any(missing.values()):
            error = "未连接整包所需工具：" + "、".join(sorted({tool for tools in missing.values() for tool in tools}))
        return {"workers": [{"name": name, "description": tpl.description,
                             "standalone": name in cases,
                             "missing_tools": missing[name],
                             "cases": [input_view(case) for case in cases.get(name, {}).values()]}
                            for name, tpl in sorted(definition.workers.items())],
                "package_ready": error is None, "package_problem": error,
                "integration": [input_view(case) for case in integration],
                "jobs": self.list(item["id"])}

    def _read(self, job_id):
        if not JOB_ID.fullmatch(job_id):
            return None
        try:
            with self._io_lock:
                row = json.loads((self.root / job_id / "job.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if row["status"] == "running" and self._active != job_id:
            row.update(status="interrupted", error="桌面服务已重启，评测中断。")
        return row

    def _save(self, row):
        path = self.root / row["id"] / "job.json"
        temp = path.with_suffix(".tmp")
        with self._io_lock:
            write_json(temp, row)
            temp.replace(path)

    @staticmethod
    def _public(row):
        return {k: v for k, v in row.items() if k != "report_path"}

    def list(self, workflow_id):
        rows = []
        for path in self.root.glob("*/job.json"):
            row = self._read(path.parent.name)
            if row and row["workflow"] == workflow_id:
                rows.append(self._public(row))
        return sorted(rows, key=lambda row: row["created_at"], reverse=True)[:30]

    def _report(self, row):
        path = row.get("report_path")
        if not path:
            return None
        source = Path(path).resolve()
        if not source.is_relative_to((self.root / row["id"]).resolve()):
            raise ValueError("evaluation report is outside the job")
        return json.loads(source.read_text(encoding="utf-8"))

    def start(self, item, payload):
        if not isinstance(payload, dict) or set(payload) - {"mode", "worker", "case", "baseline"}:
            raise ValueError("invalid evaluation options")
        mode, worker, case_id = (payload.get(key) for key in ("mode", "worker", "case"))
        if mode not in ("worker", "package"):
            raise ValueError("mode must be worker or package")
        if mode == "worker" and (not isinstance(worker, str) or not isinstance(case_id, str)):
            raise ValueError("choose a worker and case")
        previous_id = payload.get("baseline")
        baseline = None
        if previous_id is not None:
            previous = self._read(previous_id) if isinstance(previous_id, str) else None
            if (not previous or previous["workflow"] != item["id"] or previous["mode"] != mode
                    or previous.get("worker") != worker or previous.get("case") != case_id):
                raise ValueError("baseline must be from the same workflow, worker and case")
            baseline = self._report(previous)
            if baseline is None:
                raise ValueError("baseline is missing evaluation evidence")
        external = self._tools()
        workflow = self._definition(item, external)
        case = None
        if mode == "worker":
            choices, _, _ = self._inventory(item, workflow)
            case = choices.get(worker, {}).get(case_id)
            if case is None:
                raise ValueError("worker or case is unavailable")
            if missing := self._missing(workflow.workers[worker], external):
                raise ValueError("未连接所需工具：" + "、".join(missing))
            workflow = isolate_workflow_worker(workflow, worker, external)
        else:
            self._plan(item, workflow)
            WorkflowDef.from_dict(workflow.to_dict(), base_dir=workflow.base_dir,
                                  known_tools=set(external))
        row = {"id": uuid.uuid4().hex[:20], "workflow": item["id"], "mode": mode,
               "worker": worker, "case": case_id, "baseline": previous_id, "status": "running",
               "created_at": time.time(), "stage": worker or "configuration"}
        with self._lock:
            if self._active:
                raise RuntimeError("已有评测正在执行")
            self._active = row["id"]
        try:
            self._save(row)
            self.manager._pool.submit(lambda: self._execute(item, row, workflow, case, baseline, external))
        except BaseException:
            self._save({**row, "status": "error", "error": "无法调度验证"})
            with self._lock:
                self._active = None
            raise
        return self._public(row)

    def _execute(self, item, row, workflow, case, baseline, external):
        row = dict(row)
        output = self.root / row["id"]

        def stage(name):
            row["stage"] = name
            self._save(row)

        try:
            provider = self.manager.provider_factory()
            options = {
                "output_dir": output, "provider": provider,
                "model": os.environ.get("FORCHAT_MODEL") or getattr(provider, "default_model", "fake"),
                "external_tools": external, "skill_loader": self.manager.skill_loader or build_skill_loader(),
                "baseline": baseline,
            }
            if case is not None:
                guard = self.manager.guard
                if isinstance(getattr(guard, "__self__", None), Policy):
                    guard = None
                result = evaluate_definition(workflow, [case], subject=f"worker:{row['worker']}",
                                             reference=item["id"], guard=guard, pricing=self.manager.pricing,
                                             **options)
                comparison = result.get("comparison", {}).get("status")
                attempt = result["attempts"][0]
                outcome = attempt["outcome"]
                if outcome == "environment_error":
                    status = "environment_error"
                elif comparison in {"unchanged", "regressed", "inconclusive"}:
                    status = "no_progress" if comparison == "unchanged" else comparison
                else:
                    status = outcome
                row.update(status=status, report_path=result["summary_path"])
            else:
                package = Path(item["path"]).resolve()
                result = validate_workflow(package, package / "validation.plan.json",
                                           known_definition=workflow, allowed_case_roots=(package, self.library),
                                           on_stage=stage, output=options.pop("output_dir"),
                                           session_dir=output, **options)
                row.update(status=result["status"], report_path=result["result_path"])
            row["duration"] = round(time.time() - row["created_at"], 3)
        except Exception as exc:  # one job failure must not stop the desktop sidecar
            row.update(status="error", error=str(exc))
        finally:
            try:
                self._save(row)
            finally:
                with self._lock:
                    self._active = None

    @staticmethod
    def _groups(row, report):
        workers = [(row["worker"], report)] if row["mode"] == "worker" else report["workers"].items()
        groups = [("worker", name, group) for name, group in workers]
        if row["mode"] == "package" and report["integration"] is not None:
            groups.append(("team", "integration", report["integration"]))
        return groups

    def result(self, workflow_id, job_id):
        row = self._read(job_id)
        if not row or row["workflow"] != workflow_id:
            return None
        report = self._report(row)
        if report is None:
            return {"job": self._public(row), "stages": []}
        previous = self._read(row["baseline"]) if row.get("baseline") else None
        old_report = self._report(previous) if previous else None
        old_groups = {(kind, name): group for kind, name, group in self._groups(previous, old_report)} if old_report else {}

        def attempt_view(kind, name, attempt):
            prior = next((item for item in old_groups.get((kind, name), {}).get("attempts", [])
                          if (item["fixture_id"], item["repeat"]) == (attempt["fixture_id"], attempt["repeat"])), None)
            view = {key: value for key, value in attempt.items()
                    if key in {"fixture_id", "input", "worker", "before_checks", "checks", "change",
                               "evaluation", "files", "runtime", "runtime_checks", "expected_worker_verdict",
                               "outcome", "wall_seconds"}}
            if prior is not None:
                view["previous_checks"] = [*prior["checks"]["checks"], *prior["runtime_checks"]]
            return view

        return {"job": self._public(row), "blocked_at": report.get("blocked_at"),
                "error": report.get("error"), "stages": [
                    {"name": name, "kind": kind, "scope": group["evidence_scope"], "model": group["model"],
                     "comparison": group.get("comparison"),
                     "attempts": [attempt_view(kind, name, attempt) for attempt in group["attempts"]]}
                    for kind, name, group in self._groups(row, report)
                ]}

    def file(self, workflow_id, job_id, stage, attempt, index):
        row = self._read(job_id)
        if not row or row["workflow"] != workflow_id:
            return None
        report = self._report(row)
        if report is None:
            return None
        try:
            result = self._groups(row, report)[stage][2]["attempts"][attempt]
            entry = result["files"][index]
        except (IndexError, KeyError):
            return None
        root = (Path(result["workspace"]) if entry["area"] == "workspace"
                else Path(result["run_dir"]) / "artifacts").resolve()
        target = (root / entry["path"]).resolve()
        if (not root.is_relative_to((self.root / job_id).resolve())
                or not target.is_relative_to(root) or not target.is_file()):
            return None
        return target
