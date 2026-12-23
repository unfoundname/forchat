"""Host operations for bundled plugin workspaces."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from urllib.parse import quote

from .background_jobs import BackgroundJobs
from .background_runner import OnDemandRunner
from .code_audit import step as audit_step
from .event_schema import MAX_PAYLOAD_BYTES
from .note_library_http import NoteLibraryHttp
from .project_input import git_project_root
from .project_tasks import _PROJECT_ID
from .run_download import download_headers, office_preview_response, office_requested
from .trigger_http import _read_json
from .trigger_rule_http import local_trigger_client


AUDIT_PLUGIN = "forchat-code-audit"
_JOB_ID = re.compile(r"job-[a-f0-9]{32}\Z")
_ARTIFACT_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,119}\Z")
_TEXT_TYPES = {"text/markdown", "text/plain", "application/json"}
_REPORT = "report.md"


@dataclass(frozen=True)
class AuditScope:
    project_id: str
    name: str
    repo: Path | None
    legacy_repo: str | None


def _artifact_url(scope: AuditScope, job_id: str, name: str) -> str:
    return f"/projects/{scope.project_id}/audit/jobs/{job_id}/artifacts/{quote(name, safe='')}"


def _public_job(scope: AuditScope, job: dict) -> dict:
    return {
        **{key: value for key, value in job.items() if key not in ("payload", "artifacts")},
        "artifacts": [{**item, "url": _artifact_url(scope, job["id"], item["name"])}
                      for item in job["artifacts"]],
    }


def _scoped_request_id(project_id: str, request_id: object) -> str | None:
    if request_id is None:
        return None
    if not isinstance(request_id, str) or not _ARTIFACT_NAME.fullmatch(request_id):
        raise ValueError("无效的审计任务请求 ID")
    return hashlib.sha256(f"{project_id}\0{request_id}".encode("utf-8")).hexdigest()


class ArtifactChanged(ValueError):
    pass


class PluginWorkspace:
    def __init__(self, registry, sessions, project_tasks):
        self.registry = registry
        self.sessions = sessions
        self.project_tasks = project_tasks
        profile = sessions.root.parent
        self.runner = OnDemandRunner(profile, {AUDIT_PLUGIN: audit_step})
        if BackgroundJobs.database_path(profile).is_file():
            manifest = self.registry.get(AUDIT_PLUGIN)
            if manifest and manifest.get("enabled") is not False:
                self.runner.wake()

    @cached_property
    def notes(self) -> NoteLibraryHttp:
        return NoteLibraryHttp(self.registry, self.project_tasks.manager)

    @cached_property
    def jobs(self) -> BackgroundJobs:
        return BackgroundJobs(self.sessions.root.parent)

    def get(self, handler, path: str) -> bool:
        return self._handle(handler, path, write=False)

    def post(self, handler, path: str) -> bool:
        return self._handle(handler, path, write=True)

    def _handle(self, handler, path: str, *, write: bool) -> bool:
        if self.notes.handle(handler, path, write=write):
            return True
        parts = path.strip("/").split("/")
        if parts[:1] != ["projects"] or parts[2:4] != ["audit", "jobs"]:
            return False
        if not local_trigger_client(handler, action="使用代码审计",
                                    rejected_body_limit=MAX_PAYLOAD_BYTES if write else None):
            return True
        try:
            manifest = self.registry.get(AUDIT_PLUGIN)
            if not manifest or not manifest.get("contributes") or manifest.get("enabled") is False:
                if write:
                    handler.close_connection = True
                raise LookupError("代码审计插件未启用")
            scope = self._scope(parts[1])
            if write:
                self._write(handler, scope, parts[4:], manifest)
            else:
                self._read(handler, scope, parts[4:])
        except LookupError as exc:
            if write:
                handler.close_connection = True
            handler._json(404, {"error": str(exc)})
        except ArtifactChanged as exc:
            handler._json(409, {"error": str(exc)})
        except ValueError as exc:
            if write:
                handler.close_connection = True
            handler._json(400, {"error": str(exc)[:240]})
        except (OSError, sqlite3.Error):
            if write:
                handler.close_connection = True
            handler._json(503, {"error": "当前无法访问后台任务，请稍后重试"})
        return True

    def _scope(self, project_id: str) -> AuditScope:
        projects = self.sessions.list_projects()
        project = next((item for item in projects if item["id"] == project_id), None)
        if project is None or not _PROJECT_ID.fullmatch(project_id):
            raise LookupError("找不到此项目")
        repo = git_project_root((self.project_tasks.binding(project_id) or {}).get("source"))
        # The older local workspace had no project ID. A single matching project may
        # display its history without rewriting the durable job or its evidence.
        legacy_repo = None
        if repo is not None and not any(
            item["id"] != project_id and
            (other := (self.project_tasks.binding(item["id"]) or {}).get("source")) and
            Path(other) == repo for item in projects
        ):
            legacy_repo = str(repo)
        return AuditScope(project_id, project["name"], repo, legacy_repo)

    def _job(self, scope: AuditScope, job_id: str) -> dict:
        job = self.jobs.get(job_id) if _JOB_ID.fullmatch(job_id) else None
        if not job or job["kind"] != AUDIT_PLUGIN:
            raise LookupError("找不到这次审计")
        payload = job["payload"]
        if not (payload.get("project_id") == scope.project_id or (
            "project_id" not in payload and scope.legacy_repo is not None and payload.get("repo") == scope.legacy_repo
        )):
            raise LookupError("找不到这次审计")
        return job

    def _artifact(self, job_id: str, name: str) -> tuple[dict, bytes]:
        found = self.jobs.artifact(job_id, name) if _ARTIFACT_NAME.fullmatch(name) else None
        if not found:
            raise LookupError("找不到这项审计产物")
        metadata, content = found
        if len(content) != metadata["size"] or hashlib.sha256(content).hexdigest() != metadata["sha256"]:
            raise ArtifactChanged("产物内容与登记的 SHA-256 不符")
        return metadata, content

    def _read(self, handler, scope: AuditScope, parts: list[str]) -> None:
        if not parts:
            jobs = self.jobs.list(AUDIT_PLUGIN, project_id=scope.project_id, legacy_repo=scope.legacy_repo)
            runner = self.jobs.runner_status()
            if not runner["online"] and any(job["status"] in {"queued", "running"} for job in jobs):
                self.runner.wake()
            handler._json(200, {"jobs": [_public_job(scope, job) for job in jobs],
                                "runner": runner,
                                "scope": {"name": scope.repo.name} if scope.repo else None})
        elif len(parts) == 1:
            handler._json(200, {"job": _public_job(scope, self._job(scope, parts[0]))})
        elif len(parts) == 3 and parts[1] == "artifacts":
            job_id, _, name = parts
            self._job(scope, job_id)
            metadata, content = self._artifact(job_id, name)
            if office_requested(handler):
                office_preview_response(handler, name, content)
                return
            inline = metadata["media_type"] in _TEXT_TYPES
            media_type = "text/plain; charset=utf-8" if inline else "application/octet-stream"
            download_headers(handler, name, len(content), media_type, inline=inline)
            try:
                handler.wfile.write(content)
            except (BrokenPipeError, ConnectionResetError):
                handler.close_connection = True
        else:
            raise LookupError("找不到代码审计接口")

    def _write(self, handler, scope: AuditScope, parts: list[str], manifest: dict) -> None:
        payload = _read_json(handler)
        if payload is None:
            return
        if not parts:
            if set(payload) - {"requestId"}:
                raise ValueError("审计任务只使用此项目已绑定的源码目录")
            if scope.repo is None:
                raise ValueError("请先为此项目绑定本地 Git 项目目录")
            job = self.jobs.submit(AUDIT_PLUGIN, {"repo": str(scope.repo),
                                   "project_id": scope.project_id, "project_name": scope.name},
                                   _scoped_request_id(scope.project_id, payload.get("requestId")))
            if job["status"] in {"queued", "running"}:
                self.runner.wake()
            handler._json(202, {"job": _public_job(scope, job)})
            return
        if len(parts) != 2:
            raise LookupError("找不到代码审计接口")
        if payload:
            raise ValueError("此操作不需要请求参数")
        job_id, action = parts
        job = self._job(scope, job_id)
        if action == "session":
            if job["status"] == "completed":
                handler._json(201, self._report_session(scope, job_id, manifest))
            else:
                handler._json(409, {"error": "审计完成后可打开报告会话"})
        elif action in {"pause", "resume", "stop"}:
            updated = self.jobs.control(job_id, action)
            if action == "resume" and updated["status"] == "queued":
                self.runner.wake()
            handler._json(200, {"job": _public_job(scope, updated)})
        else:
            raise LookupError("找不到代码审计接口")

    def _report_session(self, scope: AuditScope, job_id: str, manifest: dict) -> dict:
        template = next((item for item in manifest["contributes"].get("sessions", [])
                         if item["id"] == "report"), None)
        if not template:
            raise LookupError("插件未声明报告会话模板")
        metadata, report = self._artifact(job_id, _REPORT)
        link = _artifact_url(scope, job_id, _REPORT)
        source = {
            "plugin_id": AUDIT_PLUGIN, "plugin_version": manifest["version"],
            "template_id": template["id"], "job_id": job_id,
            "report": {"name": _REPORT, "sha256": metadata["sha256"], "url": link},
        }
        excerpt = report.decode("utf-8", errors="replace")[:12000]
        context = "\n".join(f"> {line}" for line in excerpt.splitlines())
        return self.sessions.create(
            template["title"], scope.project_id, scope.name, source=source,
            context_text=f"已载入此项目的审计结果。\n\n[打开原始报告]({link})\n\n{context}",
        )
