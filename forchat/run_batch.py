"""Submit trusted, version-pinned local projects to the ordinary run queue."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from contextlib import contextmanager
from collections.abc import Callable
from pathlib import Path

from .atomic_file import write_atomic_bytes, write_atomic_text
from .input_snapshot import freeze_input_tree, tree_sha256
from .primitives import EventLog
from .primitives.worker_events import project_worker_events
from .run_batch_proof import publication_proof
from .run_definition import load_definition
from .run_skills import capture_skills, read_skill_snapshot, write_skill_snapshot
from .skills import package_skill_loader
from .tool_bridge import build_skill_loader


_PROJECT_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")
_BATCH_ID = re.compile(r"[0-9a-f]{12}\Z")
_BATCH_RUN_ID = re.compile(r"batch-([0-9a-f]{12})-[0-9a-f]{12}\Z")
_DIGEST = re.compile(r"[0-9a-fA-F]{64}\Z")
_RETRYABLE = {"failed", "partial", "interrupted", "cancelled"}
_LIVE = {"running", "queued", "paused"}


def _pinned_directory(spec) -> dict[str, str]:
    if not isinstance(spec, dict) or set(spec) != {"path", "sha256"}:
        raise ValueError("批次输入目录须指定 path 和 sha256")
    path, digest = spec["path"], spec["sha256"]
    if not _relative_path(path) or not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ValueError("批次输入 path 须是普通相对目录，sha256 须为 64 位十六进制摘要")
    return {"path": path, "sha256": digest.lower()}


def _relative_path(path) -> bool:
    return (isinstance(path, str) and bool(path) and not any(char in path for char in "\\:*?\x00")
            and not any(part in ("", ".", "..") for part in path.split("/")))


def _manifest(payload: bytes) -> dict:
    data = json.loads(payload.decode("utf-8"))
    required = {"version", "workflow", "projects"}
    if (not isinstance(data, dict) or not required <= set(data) <= required | {"publication"}
            or type(data["version"]) is not int or data["version"] != 1):
        raise ValueError("批次清单须是含 version=1、workflow、projects 的 JSON 对象")
    if not isinstance(data["projects"], list) or not data["projects"]:
        raise ValueError("批次清单须列出至少一个项目")
    ids = set()
    data["workflow"] = _pinned_directory(data["workflow"])
    if "publication" in data:
        publication = data["publication"]
        if (not isinstance(publication, dict) or set(publication) != {"template", "manifest"}
                or not isinstance(publication["template"], str) or not publication["template"].strip()
                or not _relative_path(publication["manifest"])):
            raise ValueError("publication 须指定整合模板名和工作区相对 manifest 路径")
    for project in data["projects"]:
        if not isinstance(project, dict) or set(project) != {"id", "goal", "seed"}:
            raise ValueError("每个批次项目须指定 id、goal、seed")
        project_id, goal = project["id"], project["goal"]
        if (not isinstance(project_id, str) or not _PROJECT_ID.fullmatch(project_id)
                or project_id.casefold() in ids or not isinstance(goal, str) or not goal.strip()):
            raise ValueError("批次项目须提供唯一的简单 ID 和非空目标")
        ids.add(project_id.casefold())
        project["seed"] = _pinned_directory(project["seed"])
    return data


def _copy_pinned_directory(base: Path, spec: dict, destination: Path) -> None:
    freeze_input_tree(base / spec["path"], destination, expected=spec["sha256"])


def _write_json(path: Path, data: dict) -> None:
    write_atomic_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


@contextmanager
def _execution_lock(directory: Path):
    log = EventLog(directory)
    try:
        with log.execution_lock():
            yield
    finally:
        log.close()


def _run_view(run_dir: Path):
    return project_worker_events(EventLog.iter_existing(run_dir))


def _reserved_elsewhere(run_dir: Path) -> bool:
    try:
        with _execution_lock(run_dir):
            return False
    except RuntimeError:
        return True


def _reserved_status(run_dir: Path, attempt: dict, fallback: str = "running") -> str:
    if attempt.get("submitted_as") == "queued" and _run_view(run_dir).current_root() is None:
        return "queued"
    return fallback


class RunBatch:
    """Stage one resolved workflow, then independently start and retry its projects."""

    def __init__(self, manager, *, terminal_result=None, read_status=None, accept_project=None):
        self.manager = manager
        self.root = manager.runs_root / ".batches"
        self._terminal = terminal_result
        self._read_status = read_status
        self._accept_project = accept_project

    @staticmethod
    def batch_for_run(run_id: str) -> str | None:
        match = _BATCH_RUN_ID.fullmatch(run_id)
        return match[1] if match else None

    @staticmethod
    def can_retry(project: dict, run_id: str) -> bool:
        attempts = project.get("attempts", [])
        return bool(attempts and not project.get("prepare_error") and attempts[-1].get("run_id") == run_id
                    and attempts[-1].get("status") in _RETRYABLE)

    def records(self):
        """Persisted batch identities and their attempts, newest batch first."""
        for path in sorted(self.root.glob("*/batch.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                yield path, self._load(self._directory(path.parent.name))
            except (OSError, ValueError):
                continue

    def submit(self, manifest_path: Path | str, *, expected_sha256: str, batch_id: str | None = None,
               on_prepared: Callable[[], None] | None = None) -> dict:
        manifest_path = Path(manifest_path).resolve(strict=True)
        payload = manifest_path.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        if not isinstance(expected_sha256, str) or digest != expected_sha256.lower():
            raise ValueError("批次清单 SHA-256 不匹配")
        data = _manifest(payload)
        batch_id = batch_id or uuid.uuid4().hex[:12]
        directory = self._directory(batch_id)
        directory.mkdir(parents=True, exist_ok=True)
        with _execution_lock(directory):
            if (directory / "batch.json").is_file():
                if self._load(directory)["manifest_sha256"] != digest:
                    raise ValueError("本次请求已提交另一份清单")
                return self.status(batch_id)
            _copy_pinned_directory(manifest_path.parent, data["workflow"], directory / "workflow-input")
            definition = load_definition(directory / "workflow-input" / "workflow.json")
            if publication := data.get("publication"):
                template = definition.workers.get(publication["template"])
                if template is None or not template.require_check_receipt:
                    raise ValueError("publication 模板必须声明 require_check_receipt")
            package = directory / "resolved" / "workflow.json"
            _write_json(package, definition.to_dict())
            write_atomic_bytes(directory / "manifest.json", payload)
            record = {"id": batch_id, "manifest_sha256": digest, "workflow": definition.name,
                      "resolved_workflow_sha256": hashlib.sha256(package.read_bytes()).hexdigest(),
                      "projects": [{**project, "attempts": []} for project in data["projects"]]}
            if any(worker.skills for worker in definition.workers.values()):
                loader = package_skill_loader(directory / "workflow-input",
                                              getattr(self.manager, "skill_loader", None) or build_skill_loader())
                record["resolved_skills_sha256"] = write_skill_snapshot(
                    package.parent, capture_skills(definition, loader))
            if publication:
                record["publication"] = publication
            for project in record["projects"]:
                try:
                    _copy_pinned_directory(manifest_path.parent, project["seed"], self._seed(directory, project))
                except (OSError, RuntimeError, ValueError) as exc:
                    project["prepare_error"] = str(exc)
            if on_prepared:
                on_prepared()
            _write_json(directory / "batch.json", record)
            for project in record["projects"]:
                if "prepare_error" not in project:
                    self._launch(directory, record, project)
        return self.status(batch_id)

    def copy_frozen_seed(self, batch_id: str, project_id: str, destination: Path) -> dict | None:
        """Copy a previously pinned project input by logical IDs, verifying the stored digest."""
        directory = self._directory(batch_id)
        record = self._load(directory)
        project = next((item for item in record["projects"] if item["id"] == project_id), None)
        if not project or project.get("prepare_error"):
            raise ValueError("该批次中没有这个项目的冻结输入")
        source = self._seed(directory, project)
        _copy_pinned_directory(directory.resolve(), {
            "path": source.relative_to(directory).as_posix(), "sha256": project["seed"]["sha256"],
        }, destination)
        return record.get("publication")

    def status(self, batch_id: str) -> dict:
        return self.status_record(self._load(self._directory(batch_id)))

    def publication_attempt(self, batch_id: str, project_id: str, expected_sha256: str,
                            run_id: str | None = None) -> tuple[Path, dict] | None:
        """Get the durable latest attempt and gate without evaluating unrelated batch runs."""
        record = self._load(self._directory(batch_id))
        if record.get("manifest_sha256") != expected_sha256:
            return None
        publication = record.get("publication")
        project = next((item for item in record["projects"] if item["id"] == project_id), None)
        attempts = project.get("attempts", []) if project else []
        if not publication or not attempts or attempts[-1].get("error"):
            return None
        identity = attempts[-1]["run_id"]
        if self.batch_for_run(identity) == batch_id and (run_id is None or run_id == identity):
            return self.manager.runs_root / identity, publication
        return None

    def status_record(self, record: dict) -> dict:
        """Resolve attempts in a freshly read record, including records() results."""
        statuses = set()
        for project in record["projects"]:
            for attempt in project["attempts"]:
                attempt.update(self._result(attempt, record, project))
            latest = project["attempts"][-1] if project["attempts"] else {}
            initial = "failed" if "prepare_error" in project else "interrupted"
            project.update(run_id=latest.get("run_id"), status=latest.get("status", initial))
            for key in ("verdict", "artifacts", "error", "proof"):
                if key in latest:
                    project[key] = latest[key]
            if not latest:
                project["error"] = project.get("prepare_error", "项目未完成派发")
            statuses.add(project["status"])
        if "pending" in statuses or statuses & _LIVE:
            record["status"] = "running"
        elif statuses == {"done"}:
            record["status"] = "done"
        else:
            record["status"] = "partial" if statuses & {"done", "partial"} else "failed"
        return record

    def retry(self, batch_id: str, project_id: str, *, expected_run_id: str | None = None,
              request_id: str | None = None) -> dict:
        directory = self._directory(batch_id)
        if not (directory / "batch.json").is_file():
            raise ValueError(f"批次不存在：{batch_id}")
        with _execution_lock(directory):
            record = self._load(directory)
            project = next((item for item in record["projects"] if item["id"] == project_id), None)
            if project is None:
                raise ValueError(f"批次项目不存在：{project_id}")
            if project.get("prepare_error"):
                raise ValueError(f"项目没有已准备的冻结输入：{project_id}")
            if request_id and any(item.get("retry_request_id") == request_id for item in project["attempts"]):
                return self.status(batch_id)
            previous = None
            if project["attempts"]:
                previous = project["attempts"][-1]
                if expected_run_id is not None and previous["run_id"] != expected_run_id:
                    raise ValueError("只可重试该批次项目的最近一次失败运行")
                latest = self._result(previous, record, project)
                if latest["status"] not in _RETRYABLE:
                    raise ValueError(f"项目当前状态不能重试：{latest['status']}")
            elif expected_run_id is not None:
                raise ValueError("此批次项目没有这条运行记录")
            self._launch(directory, record, project, retry_of=previous["run_id"] if previous else None,
                         request_id=request_id)
        return self.status(batch_id)

    def _launch(self, directory: Path, record: dict, project: dict, *, retry_of: str | None = None,
                request_id: str | None = None) -> None:
        run_id = f"batch-{record['id']}-{uuid.uuid4().hex[:12]}"
        attempt = {"run_id": run_id, "submitted_as": "submitting"}
        if retry_of:
            attempt["retry_of"] = retry_of
        if request_id:
            attempt["retry_request_id"] = request_id
        project["attempts"].append(attempt)
        _write_json(directory / "batch.json", record)
        try:
            package = directory / "resolved" / "workflow.json"
            seed = self._seed(directory, project)
            if hashlib.sha256(package.read_bytes()).hexdigest() != record["resolved_workflow_sha256"]:
                raise ValueError("展开后的 workflow 摘要不匹配")
            if tree_sha256(seed) != project["seed"]["sha256"]:
                raise ValueError("冻结工作区种子摘要不匹配")
            accept = self._accept_project or getattr(getattr(self.manager, "project_tasks", None),
                                                     "accept_batch_version", None)
            options = {}
            if skill_digest := record.get("resolved_skills_sha256"):
                options["pinned_skills"] = read_skill_snapshot(package.parent, expected_sha256=skill_digest)
                options["pinned_definition"] = load_definition(package, run_snapshot=True)
            if accept is not None and record.get("publication"):
                options["on_finished"] = lambda run: accept(project["id"], record["id"], run.name)
            started = self.manager.start_prepared(package, seed, project["goal"], run_id, **options)
            attempt["submitted_as"] = started["status"]
        except (OSError, RuntimeError, ValueError) as exc:
            attempt["error"] = str(exc)
        _write_json(directory / "batch.json", record)

    def _result(self, attempt: dict, batch: dict, project: dict) -> dict:
        if "error" in attempt:
            return {"status": "failed", "error": attempt["error"]}
        run_id = attempt["run_id"]
        publication = batch.get("publication")
        tasks = getattr(self.manager, "project_tasks", None)
        archived = getattr(tasks, "batch_archive_result", None)
        latest = attempt is project["attempts"][-1]
        if publication and archived is not None:
            if result := archived(project["id"], batch, run_id, latest=latest):
                return result
        current = (self._read_status or self.manager.status)(run_id)
        run_dir = self.manager.runs_root / run_id
        status = current["status"] if current else "unknown"
        if status == "external":
            return {"status": _reserved_status(run_dir, attempt)}
        if status in _LIVE or (status in ("unknown", "interrupted") and not (current or {}).get("finished")):
            if current and current.get("alive"):
                return {"status": status}
            if run_dir.is_dir() and _reserved_elsewhere(run_dir):
                return {"status": _reserved_status(run_dir, attempt, status if status in _LIVE else "running")}
            current = self.manager.status(run_id)
            status = current["status"] if current else "interrupted"
            if status == "external":
                return {"status": _reserved_status(run_dir, attempt)}
            if status in _LIVE or (status in ("unknown", "interrupted") and not (current or {}).get("finished")):
                return {"status": "interrupted"}
        if status == "cancelled":
            return {"status": "cancelled"}
        result = (self._terminal(run_dir, status, publication) if self._terminal is not None
                  else self.terminal_result(run_dir, status, publication, _run_view(run_dir)))
        if latest and archived is not None and result.get("proof") and result["status"] == "done":
            return archived(project["id"], batch, run_id, latest=True, recover=True) or result
        return result

    @staticmethod
    def terminal_result(run_dir, status, publication, view):
        report = view.latest_report(root_only=True) or {}
        verdict = report.get("verdict")
        if verdict == "PARTIAL":
            status = "partial"
        elif status != "done" or verdict != "PASS":
            status = "failed"
        result = {"status": status, "verdict": verdict, "artifacts": report.get("artifacts", [])}
        if status == "done" and publication:
            try:
                result["proof"] = publication_proof(run_dir, view, publication)
            except (OSError, RuntimeError, ValueError) as exc:
                result.update(status="failed", error=str(exc))
        return result

    def _directory(self, batch_id: str) -> Path:
        if not isinstance(batch_id, str) or not _BATCH_ID.fullmatch(batch_id):
            raise ValueError("无效批次 ID")
        return self.root / batch_id

    @staticmethod
    def _load(directory: Path) -> dict:
        try:
            return json.loads((directory / "batch.json").read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ValueError(f"批次不存在：{directory.name}") from exc

    @staticmethod
    def _seed(directory: Path, project: dict) -> Path:
        return directory / "seeds" / f"p-{project['id']}"
