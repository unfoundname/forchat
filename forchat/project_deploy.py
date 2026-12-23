"""Owner-invoked deployment history for accepted project versions."""
from __future__ import annotations

import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import uuid4

from .primitives import DeploymentPlan, RollbackPoint
from .primitives.store import execution_lock
from .project_connections import DeploymentConflict, ProjectConnections
from .project_deploy_transport import (
    SHA256,
    VERSION_ID,
    release_bundle,
)
from .project_state import read_project_state, write_project_state
from .project_tasks import _PROJECT_ID
from .remote_wire import RemoteRejected
from .secrets_runtime import redact_secrets

_CONTROLS = {"start": "started", "stop": "stopped", "restart": "restarted"}


def _request(target, project, action):
    request = {"action": action, "projectId": project}
    if target.get("kind") != "application":
        request.update(remoteDirectory=target["remoteDirectory"], healthUrl=target["healthUrl"])
    return request


def _issue(exc):
    return redact_secrets(str(exc))[:350] or "远程操作未能完成。"


def _reference(raw: object) -> dict | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("服务器返回了无效的版本记录。")
    keys = ("versionId", "version", "digest")
    if (any(not isinstance(raw.get(key), str) for key in keys) or not VERSION_ID.fullmatch(raw["versionId"])
            or not SHA256.fullmatch(raw["digest"]) or len(raw["version"]) > 30):
        raise ValueError("服务器返回了无效的版本记录。")
    return {key: raw[key] for key in keys}


def _checks(raw: object) -> list[dict]:
    checks = []
    if isinstance(raw, list):
        for item in raw[:12]:
            if not isinstance(item, dict) or item.get("phase") not in ("package", "publish", "rollback", "restore"):
                continue
            status = item.get("status")
            checks.append({"phase": item["phase"], "status": status if type(status) is int else None,
                           "ok": item.get("ok") is True})
    return checks


class ProjectDeployments(ProjectConnections):

    def _record(self, project_id: str) -> Path:
        if (not isinstance(project_id, str) or not _PROJECT_ID.fullmatch(project_id)
                or not any(item["id"] == project_id and not item.get("archived")
                           for item in self.tasks.sessions.list_projects())):
            raise LookupError("项目不存在。")
        return self.root / project_id / "state.json"

    _write = staticmethod(write_project_state)

    def _read(self, path: Path) -> dict:
        state = read_project_state(path)
        return {"target": None, "current": None, "previous": None, "history": []} if state is None else state

    def _reserve(self, path: Path) -> ExitStack:
        path.parent.mkdir(parents=True, exist_ok=True)
        with ExitStack() as lease:
            try:
                lease.enter_context(execution_lock(path.parent))
            except RuntimeError as exc:
                raise DeploymentConflict("项目已有一项部署操作正在进行。") from exc
            return lease.pop_all()

    def _recover(self, path: Path) -> dict:
        # The caller owns the lease. A lingering running record is now orphaned.
        state = self._read(path)
        if self._running(state):
            state["history"][0].update(status="failed", finishedAt=time.time(),
                                       error="本机部署请求中断。请以服务器当前状态为准，下一次连接会核对版本。")
            self._write(path, state)
        return state

    @staticmethod
    def _running(state: dict) -> bool:
        return bool(state["history"] and state["history"][0]["status"] == "running")

    def state(self, project_id: str) -> dict:
        path = self._record(project_id)
        state = self._read(path)
        if self._running(state):
            try:
                with self._reserve(path):
                    state = self._recover(path)
            except DeploymentConflict:
                pass  # Another instance or process is still running the job.
        return self._view(project_id, state)

    def _view(self, project_id, state):
        view = {**state}
        with self._lock:
            peer = self._receivers.get(project_id)
            if (state["target"] or {}).get("kind") == "application":
                link = self._link(project_id, state["target"])
                view.update(paired=bool(link), connection=link.get("connection") if link else None)
                if link and link.get("desktop"):
                    view["desktop"] = link["desktop"].state()
        if peer:
            view["receiver"] = peer.state()
        return view



    def _observe(self, state, project_id, reply=None, error=None):
        target = state["target"]
        status = {"ok": not error, "checkedAt": time.time()}
        if error:
            status.update(error=error)
        else:
            status.update(system=str(reply.get("system", ""))[:64], hostname=str(reply.get("hostname", ""))[:128],
                          current=_reference(reply.get("current")), checks=_checks(reply.get("checks")))
            if "current" in reply and "previous" in reply:
                state.update(current=status["current"], previous=_reference(reply.get("previous")))
        if target.get("kind") == "application":
            if not error:
                process = reply.get("process")
                if not isinstance(process, dict) or process.get("status") not in (
                        "running", "starting", "stopped", "failed", "unhealthy"):
                    raise ValueError("接收端返回了未知运行状态。")
                status.update(entry=str(reply.get("entry", ""))[:512], process=process,
                              desktopAvailable=reply.get("desktopAvailable") is True)
            if link := self._link(project_id, target):
                link["connection"] = status
        else:
            state["connection"] = status
        return status

    def probe(self, project_id: str, action="probe") -> dict:
        path = self._record(project_id)
        with self._reserve(path):
            state = self._recover(path)
            target = state["target"]
            if not target:
                raise DeploymentConflict("请先保存目标服务器。")
            if action not in ("probe", "status") or (action == "status" and target.get("kind") != "application"):
                raise ValueError("此目标不支持应用状态查询。")
            request = _request(target, project_id, action)
            before = state.copy()
            try:
                reply = self._send(target, request)
                if not isinstance(reply, dict) or reply.get("status") != "connected":
                    raise ValueError(str(reply.get("error") or "服务器没有返回就绪状态。")
                                     if isinstance(reply, dict) else "服务器没有返回就绪状态。")
                status = self._observe(state, project_id, reply)
            except (OSError, RuntimeError, ValueError) as exc:
                status = self._observe(state, project_id, error=_issue(exc))
            if state != before:
                self._write(path, state)
            return status

    def start(self, project_id: str, action: str, version_id=None, artifact_index=None) -> str:
        if action not in ("publish", "rollback") and action not in _CONTROLS:
            raise ValueError("无法识别此部署操作。")
        if action == "publish" and (not isinstance(version_id, str) or not VERSION_ID.fullmatch(version_id)):
            raise ValueError("请选择项目已验收的版本。")
        if artifact_index is not None and (type(artifact_index) is not int or artifact_index < 0 or action != "publish"):
            raise ValueError("无效的交付文件编号。")
        path = self._record(project_id)
        with self._reserve(path) as lease:
            state = self._recover(path)
            target = state["target"]
            if target is None:
                raise DeploymentConflict("请先保存目标服务器。")
            current, previous = state["current"], state["previous"]
            application = target.get("kind") == "application"
            if artifact_index is not None and not application:
                raise ValueError("静态站点不接受应用包。")
            if application:
                link = self._link(project_id, target)
                connection = (link or {}).get("connection") or {}
                if not connection.get("ok") or not connection.get("entry"):
                    raise DeploymentConflict("请先连接已开启应用运行的接收端。")
                if action == "publish" and not target["archivePath"] and artifact_index is None:
                    raise ValueError("请先选择验收归档或填写版本内的 ZIP 路径。")
            if action in _CONTROLS and (not application or not current):
                raise DeploymentConflict("请先部署一个可运行的应用版本。")
            if action == "rollback" and not previous:
                raise DeploymentConflict("这个项目没有可用的回滚版本。")
            reference = previous if action == "rollback" else current if action in _CONTROLS else None
            requested_id = reference["versionId"] if reference else version_id
            release = target["host"] + ":" + (target["receiverId"] if application else target["remoteDirectory"])
            steps = ("核对验收版本", "更新服务器", "验证线上首页")
            if application:
                steps = ("核对版本", "更新应用进程", "检查运行状态")
            plan = DeploymentPlan(release, steps=steps,
                                  rollback=RollbackPoint(uuid4().hex, release, current["versionId"]) if current else None)
            job = {"id": uuid4().hex, "action": action, "versionId": requested_id,
                   "version": reference["version"] if reference else requested_id, "status": "running",
                   "startedAt": time.time(), "checks": [], "plan": plan.to_dict()}
            if artifact_index is not None:
                job["artifactIndex"] = artifact_index
            state["history"] = [job, *state["history"]][:40]
            self._write(path, state)
            # Hand the same OS lock to the worker without a gap after the write.
            worker_lease = lease.pop_all()
            try:
                thread = Thread(target=self._run, args=(path, project_id, target, current, job, worker_lease),
                                daemon=True)
                thread.start()
            except RuntimeError:
                with worker_lease:
                    job.update(status="failed", finishedAt=time.time(), error="无法启动部署执行。")
                    self._write(path, state)
                raise
            return job["id"]

    def _run(self, path: Path, project_id: str, target: dict, current: dict | None, job: dict, lease: ExitStack) -> None:
        with lease:
            self._complete(path, project_id, target, current, job)

    def _complete(self, path: Path, project_id: str, target: dict, current: dict | None, job: dict) -> None:
        release = {**job}
        args = {**_request(target, project_id, job["action"]), "versionId": job["versionId"],
                "expectedVersionId": current["versionId"] if current else None}
        updates = {"target": target}
        try:
            result = self._execute(project_id, target, args, release)
            if not isinstance(result, dict):
                raise ValueError("服务器未返回有效的回执。")
            status = result.get("status")
            if status == "connected" and job["action"] in _CONTROLS:
                status = _CONTROLS[job["action"]]
            elif status not in ("published", "rolled_back", "failed"):
                raise ValueError("服务器返回了无效的部署状态。")
            release.update(status=status, checks=_checks(result.get("checks")))
            if "current" in result and "previous" in result:
                self._observe(updates, project_id, result)
            elif status != "failed":
                raise ValueError("远程回执缺少实际版本记录。")
            if result.get("error"):
                release["error"] = redact_secrets(str(result["error"]))[:350]
        except RemoteRejected as exc:
            release.update(status="failed", error=_issue(exc))
            try:
                actual = self._send(target, _request(target, project_id, "status"))
                self._observe(updates, project_id, actual)
            except (OSError, RuntimeError, ValueError) as failure:
                self._observe(updates, project_id, error=_issue(failure))
        except (LookupError, OSError, RuntimeError, ValueError) as exc:
            release.update(status="failed", error=_issue(exc))
            if release.get("transferring"):
                self._observe(updates, project_id, error=release["error"])
        finally:
            release.pop("transferring", None)
            release["finishedAt"] = time.time()
            state = self._read(path)
            if state["history"] and state["history"][0]["id"] == job["id"]:
                state["history"][0] = release
                state.update(updates)
                self._write(path, state)

    def _execute(self, project_id: str, target: dict, args: dict, release: dict) -> dict:
        with ExitStack() as cleanup:
            package = None
            if args["action"] == "publish":
                snapshot, record = self.tasks.accepted_version(project_id, args["versionId"])
                release["version"] = "v" + str(record["number"])
                digest = record["accepted_sha256"]
                directory = cleanup.enter_context(TemporaryDirectory(prefix="forchat-deploy-"))
                package, archive_sha, entry_sha = release_bundle(snapshot, record, target, Path(directory),
                                                               release.get("artifactIndex"))
                release["archiveSha256"] = archive_sha
                args["release"] = {"versionId": args["versionId"], "version": release["version"], "digest": digest}
                if entry_sha:
                    args["release"]["entrySha256"] = entry_sha
                args["archiveSha256"] = archive_sha
            release["transferring"] = True
            return self._send(target, args, package)
