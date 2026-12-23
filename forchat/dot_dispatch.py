"""Personal Dot's project inventory and version-pinned batch dispatch."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from .desktop_workspace import workspace_snapshot
from .project_setup import create_project_with_source
from .project_task_input import freeze_task_input, task_source_messages
from .project_task_workflow import project_task_workflow
from .project_tasks import ProjectTasks
from .run_batch import RunBatch, tree_sha256
from .run_definition import load_definition
from .session_store import DOT_SESSION
from .skills import copy_package_skills


class DotInputError(ValueError):
    """A request error whose text can be shown in the discussion."""


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _encode(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")


def _project_specs(items, message_id):
    if not isinstance(items, list) or not items:
        raise DotInputError("请至少提供一个新项目的名称和目标。")
    projects = []
    seen = set()
    for item in items:
        if not isinstance(item, dict) or set(item) - {"name", "goal", "seed", "attachment_ids"}:
            raise DotInputError("请为每个项目提供 name、goal，以及需要的 seed 或 attachment_ids。")
        name, goal = item.get("name"), item.get("goal")
        if not isinstance(name, str) or not name.strip() or not isinstance(goal, str) or not goal.strip():
            raise DotInputError("每个项目必须提供名称和目标。")
        name = name.strip()
        if name.casefold() in seen:
            raise DotInputError("同一批次中的项目不能重名。")
        seen.add(name.casefold())
        seed = item.get("seed")
        if seed is not None and (not isinstance(seed, dict) or set(seed) != {"batch_id", "project_id"}
                                 or not all(isinstance(v, str) and v for v in seed.values())):
            raise DotInputError("冻结 seed 只接受 batch_id 和 project_id。")
        project_id = "p-" + _digest(_encode([message_id, name.casefold()]))[:16]
        attachment_ids = item.get("attachment_ids", [])
        if not isinstance(attachment_ids, list):
            raise DotInputError("每个项目的 attachment_ids 须为附件 ID 数组。")
        projects.append({"id": project_id, "name": name, "goal": goal.strip(), "seed": seed,
                         "attachment_ids": attachment_ids})
    return projects


class DotDispatch:
    def __init__(self, manager, store, registry, message_id, available, *, session_workflow=None):
        self.store = store
        self.registry = registry
        self.manager = manager
        self.message_id = message_id
        self.session_workflow = session_workflow
        self.available = available
        self.tasks = getattr(manager, "project_tasks", None) or ProjectTasks(manager, store)
        self.batch = RunBatch(manager, accept_project=self.tasks.accept_batch_version)

    def _check_current_turn(self):
        session = self.store.get(DOT_SESSION, materialize_messages=False)
        if session is None:
            raise DotInputError("找不到本次派工对应的 Dot 会话。")
        try:
            source = task_source_messages(session, self.message_id, require_latest=True)[-1]
        except ValueError as exc:
            raise DotInputError(str(exc)) from exc
        if session.get("workflow_id") != self.session_workflow:
            raise DotInputError("会话的工作流已变更，请按新的选择重新确认。")
        return source

    def selected_project(self):
        return (self.store.dot_selected_project() or {}).get("id")

    def control_run(self, action, project_id, run_id):
        project_id = project_id or self.selected_project()
        if not isinstance(run_id, str) or not any(run["id"] == run_id for run in self.project_runs(project_id)):
            raise DotInputError("请选择该项目运行记录中的运行 ID。")
        with self.store.current_turn_write(DOT_SESSION, self.message_id):
            self._check_current_turn()
            state = self.manager.scheduled_run_status(run_id)
            if state not in {"queued", "running", "paused"}:
                raise DotInputError("只能暂停或继续当前执行器中的运行。历史运行可从项目记录查看。")
            if action == "pause":
                changed = state != "paused" and self.manager.pause(run_id)
            elif action == "resume":
                changed = state == "paused" and self.manager.resume(run_id, active_only=True)
            else:
                raise DotInputError("运行控制操作须为 pause 或 resume。")
        observed = self.manager.scheduled_run_status(run_id)
        if observed is None:
            observed = (self.manager.status(run_id) or {}).get("status", "unknown")
        return {"project_id": project_id, "run_id": run_id, "status": observed, "changed": bool(changed)}

    def select_project(self, project_id):
        with self.store.current_turn_write(DOT_SESSION, self.message_id):
            self._check_current_turn()
            project = next((row for row in self.store.list_projects()
                            if row["id"] == project_id and not row.get("archived")), None)
            if project is None:
                raise DotInputError("请选择 inventory 中未归档的项目 ID。")
            self.store.select_dot_project(project_id)
        return {"project_id": project_id, "name": project["name"], "selected": True}

    def _check_directory_access(self):
        if self._check_current_turn().get("access_mode") != "full":
            raise DotInputError("关联本机工作目录需要当前用户消息具有完全访问权限。")

    def create_project(self, name, source, mode):
        self._check_directory_access()
        try:
            project = create_project_with_source(self.tasks, {"name": name, "source": source, "mode": mode},
                                                 create_directory=True, reuse_matching=True)
        except ValueError as exc:
            raise DotInputError(str(exc)) from exc
        return {**self.select_project(project["id"]), "source": self.tasks.binding(project["id"])["source"]}

    def bind_project(self, project_id, source):
        self._check_directory_access()
        if not any(row["id"] == project_id and not row.get("archived") for row in self.store.list_projects()):
            raise DotInputError("请选择 inventory 中未归档的项目 ID。")
        try:
            binding = self.tasks.bind(project_id, source)
        except ValueError as exc:
            raise DotInputError(str(exc)) from exc
        return {**self.select_project(project_id), "source": binding["source"]}

    def inventory(self):
        workspace = workspace_snapshot(self.store, self.manager)
        return {
            "selected_project_id": self.selected_project(),
            "selected_workflow_id": self.session_workflow,
            "drafts": [{key: item[key] for key in ("id", "name", "version") if key in item}
                       for item in self.registry.list() if item.get("draft") and not item.get("enabled")],
            "workflows": [{key: item[key] for key in ("id", "name", "version", "description") if key in item}
                          for item in self.registry.list() if self.available(item, self.manager)],
            "projects": [
                {"id": project["id"], "name": project["name"],
                 "maintenance_ready": self.tasks.binding(project["id"]) is not None}
                for project in workspace["projects"] if not project.get("archived")
            ],
            "batches": [{"batch_id": batch["id"], "workflow": batch["workflow"],
                         "project_ids": [card["projectId"] for card in batch["cards"]]} for batch in workspace["batches"]],
        }

    def _available_workflow(self, workflow_id):
        if not isinstance(workflow_id, str) or not workflow_id:
            raise DotInputError("请选择已启用的工作流 ID。")
        catalog = self.registry.get(workflow_id)
        if catalog is None or not self.available(catalog, self.manager):
            raise DotInputError("工作流不存在、未启用或未安装到运行服务。")
        return catalog

    def select_workflow(self, workflow_id):
        self._available_workflow(workflow_id)
        with self.store.current_turn_write(DOT_SESSION, self.message_id):
            self._check_current_turn()
            self.store.set_workflow(DOT_SESSION, workflow_id)
            self.session_workflow = workflow_id
        return {"workflow_id": workflow_id}

    def project_runs(self, project_id):
        snapshot = workspace_snapshot(self.store, self.manager)
        project = next((item for item in snapshot["projects"] if item["id"] == project_id), None)
        if project is None:
            raise DotInputError("请选择已有项目。")
        return project["runs"]

    def history(self, project_id, run_id=None):
        runs = self.project_runs(project_id)
        if run_id is None:
            return {"project_id": project_id, "runs": [
                {key: run[key] for key in ("id", "sessionId", "workflowId", "startedAt", "status", "title") if key in run}
                for run in runs]}
        run = next((item for item in runs if item["id"] == run_id), None)
        if run is None:
            raise DotInputError("这个项目没有指定的运行记录。")
        prefix = "/runs/" + quote(run_id, safe="")
        index = self.manager.reports(run_id) or {}
        final_url = None
        if index.get("finalFile") and index.get("finalSha256"):
            final_url = f"{prefix}/delivery-files/{quote(index['finalFile'])}?sha256={index['finalSha256']}"
        return {"project_id": project_id, "run": run, "final_report_url": final_url,
                "reports": [{key: stage[key] for key in ("id", "workerId", "delivery", "title", "verdict")}
                            | {"url": f"{prefix}/reports/{quote(stage['id'], safe='')}.md"}
                            for stage in index.get("stages", [])],
                "artifacts": [{"name": item["name"], "size": item["size"],
                               "url": f"{prefix}/artifacts/{quote(item['name'])}"}
                              for item in self.manager.artifacts(run_id) or []]}

    def maintain(self, project_id, goal, attachment_ids, workflow_id=None):
        if not isinstance(project_id, str) or not isinstance(goal, str) or not goal.strip():
            raise DotInputError("请选择已有验收版本或关联目录的项目，并提供最终确认的任务。")
        if not isinstance(attachment_ids, list) or not all(isinstance(item, str) for item in attachment_ids):
            raise DotInputError("请明确列出本轮有效的附件 ID，没有附件时传空数组。")
        self._check_current_turn()
        workflow = (self._available_workflow(workflow_id)["id"] if workflow_id is not None
                    else project_task_workflow(self.session_workflow)["id"])

        def prepare(seed):
            task = freeze_task_input(self.store, DOT_SESSION, self.message_id, goal, seed,
                                     attachment_ids=attachment_ids, require_latest_source=True)
            self._check_current_turn()
            return task

        try:
            result = self.tasks.submit(
                project_id, goal, request_id=self.message_id,
                workflow_id=workflow,
                task_input={"session_id": DOT_SESSION, "message_id": self.message_id,
                            "attachment_ids": attachment_ids},
                prepare=prepare,
            )
        except ValueError as exc:
            raise DotInputError(str(exc)) from exc
        return {key: result[key] for key in ("id", "project_id", "status", "session_id", "base_run_id", "workflow_id")
                if key in result}

    def _summary(self, record):
        names = {p["id"]: p["name"] for p in self.store.list_projects()}
        projects = []
        for item in record["projects"]:
            attempts = item["attempts"]
            submitted = attempts and "error" not in attempts[-1]
            projects.append({"project_id": item["id"], "name": names.get(item["id"], item["id"]),
                             "run_id": item["run_id"] if submitted else None, "status": item["status"]})
        return {"batch_id": record["id"], "workflow": record["workflow"], "status": record["status"],
                "workflow_sha256": record["resolved_workflow_sha256"], "projects": projects}

    def status(self, batch_id):
        return self._summary(self.batch.status(batch_id))

    def submit(self, workflow_id, items):
        catalog = self._available_workflow(workflow_id)
        projects = _project_specs(items, self.message_id)
        visible = workspace_snapshot(self.store, self.manager)["projects"]
        current = {label.strip().casefold(): p["id"] for p in visible for label in (p["id"], p["name"])}
        for p in projects:
            if current.get(p["name"].casefold(), p["id"]) != p["id"]:
                raise DotInputError("已存在同名项目。新项目派发不能覆盖既有项目或把它的代码视为空白。")
        source = self.manager.workflow_path(workflow_id)
        definition = load_definition(source)
        required = {worker.check_scope_source["path"] for worker in definition.workers.values() if worker.check_scope_source}
        seed_required = any(k != "goal" and spec.get("required") for k, spec in catalog.get("inputs", {}).items())
        batch_id = _digest(_encode(["dot", self.message_id, workflow_id]))[:12]
        with TemporaryDirectory(prefix="forchat-dot-dispatch-") as temporary:
            root = Path(temporary)
            package = root / "workflow"
            package.mkdir()
            (package / "workflow.json").write_bytes(_encode(definition.to_dict()))
            mounts = {name for worker in definition.workers.values() for name in worker.skills}
            copy_package_skills(source.parent, package, mounts)
            manifest = {"version": 1, "workflow": {"path": "workflow", "sha256": tree_sha256(package)}, "projects": []}
            publication = None
            for project in projects:
                seed_path = root / project["id"]
                if ref := project["seed"]:
                    proof = self.batch.copy_frozen_seed(ref["batch_id"], ref["project_id"], seed_path)
                    if proof and publication and proof != publication:
                        raise DotInputError("选择的冻结输入使用不同的交付证明。")
                    publication = proof or publication
                else:
                    if seed_required or required:
                        raise DotInputError("所选工作流需要项目输入。请提供既有批次的冻结输入引用。")
                    seed_path.mkdir()
                if any(not (seed_path / relative).is_file() for relative in required):
                    raise DotInputError("此工作流需要固定的验收输入。请为每个项目提供已冻结的批次种子。")
                goal = project["goal"]
                if project["attachment_ids"]:
                    goal = freeze_task_input(self.store, DOT_SESSION, self.message_id, goal, seed_path,
                                             attachment_ids=project["attachment_ids"], require_latest_source=True)
                manifest["projects"].append({"id": project["id"], "goal": goal,
                                             "seed": {"path": seed_path.name, "sha256": tree_sha256(seed_path)}})
            if publication:
                template = definition.workers.get(publication["template"])
                if template is None or not template.require_check_receipt:
                    raise DotInputError("冻结输入的交付契约与所选工作流不一致。")
                manifest["publication"] = publication
            payload = _encode(manifest)
            digest = _digest(payload)
            manifest_path = root / "batch.json"
            manifest_path.write_bytes(payload)
            identities = [{"id": p["id"], "name": p["name"]} for p in projects]

            def register_projects():
                self._check_current_turn()
                self.store.ensure_projects(identities)
                if publication:
                    self.tasks.claim_batch(batch_id, digest, [project["id"] for project in identities])

            record = self.batch.submit(manifest_path, expected_sha256=digest, batch_id=batch_id,
                                       on_prepared=register_projects)
        return self._summary(record)
