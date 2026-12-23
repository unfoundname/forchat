"""HTTP helpers for project inventory and discussion sessions."""
from __future__ import annotations

import json
from pathlib import Path
from subprocess import TimeoutExpired
from typing import Any

from .desktop_workspace import workspace_inventory
from .dot_dispatch import DotDispatch
from .memory_http import memory_get, memory_post
from .project_deploy_http import deployment_get, deployment_post
from .project_development_http import project_development_route
from .project_management_http import project_management_post
from .project_preview_http import versions_get
from .project_setup import configured_project_post
from .project_source_http import project_source_get
from .project_task_http import project_task_post
from .project_tasks import ProjectTasks
from .run_http import start_options
from .session_attachments import MAX_MESSAGE_BODY, parse_attachments
from .session_drafts import DraftConflict
from .session_request import preference_request as _preference_request
from .session_request import reject_mutation_request, session_browser_request
from .session_store import DOT_SESSION, SessionStore, discussion_access_mode
from .session_timing import restore_reply_times
from .template_http import save_template
from .template_inventory import workflow_templates
from .tools.dot_projects import bind_dot_projects
from .tools.edit_workflow import bind_workflow_editor
from .worker_forms import FORM_ID, MAX_FORM_BODY, WorkerFormAlreadySaved, save_worker_form
from .workflow_lab_http import lab_get, lab_post
from .workflow_registry import WorkflowRegistry

_REGISTRY = WorkflowRegistry()


def _catalog(manager):
    return getattr(manager, "workflow_registry", None) or _REGISTRY


def session_workflow_tools(workflow_id: str | None, manager, history: list[dict] | None = None,
                           *, personal: bool = False):
    return bind_workflow_editor(_catalog(manager), workflow_id, history,
                                library=manager.workflow_lab.library if personal else None)


def personal_dispatch_tools(manager, store, message_id, session_workflow):
    return bind_dot_projects(DotDispatch(manager, store, _catalog(manager), message_id, _workflow_available,
                                         session_workflow=session_workflow))


def session_access_post(handler: Any, sessions: SessionStore, session_id: str) -> None:
    try:
        payload = _preference_request(handler, "无效的访问权限请求")
        mode = discussion_access_mode(payload.get("access_mode"))
        updated = sessions.set_access_mode(session_id, mode)
    except ValueError as exc:
        handler._json(400, {"error": str(exc)})
        return
    except OSError:
        handler._json(500, {"error": "保存访问权限失败"})
        return
    handler._json(200 if updated else 404, {"access_mode": updated} if updated
                  else {"error": "session not found"})


def _workflow_available(item: dict, manager: Any) -> bool:
    if not item.get("enabled", True):
        return False
    if manager is None:
        return True
    package = manager.workflow_path(item["id"])
    definition = Path(item["path"]) / "workflow.json"
    return package is not None and package.resolve() == definition.resolve()


def session_workflow_id(value: Any, manager: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError("无效的工作流 ID")
    item = _catalog(manager).get(value)
    if item is None or not _workflow_available(item, manager):
        raise ValueError("工作流不存在或未启用")
    return value


def session_workflow_patch(handler: Any, sessions: SessionStore, session_id: str, manager: Any) -> None:
    try:
        payload = _preference_request(handler, "无效的工作流请求")
        if set(payload) != {"workflow_id"}:
            raise ValueError("请求必须提供 workflow_id")
        workflow_id = session_workflow_id(payload["workflow_id"], manager)
        updated = sessions.set_workflow(session_id, workflow_id)
    except ValueError as exc:
        handler._json(400, {"error": str(exc)})
        return
    except OSError:
        handler._json(500, {"error": "保存工作流选择失败"})
        return
    handler._json(200 if updated else 404, {"workflow_id": workflow_id} if updated
                  else {"error": "session not found"})


def session_get(handler: Any, sessions: SessionStore, path: str, tasks=None) -> bool:
    if not path.startswith("/sessions/"):
        return False
    parts = path.split("/")
    if len(parts) == 4 and parts[3] == "draft":
        draft = sessions.get_draft(parts[2])
        handler._json(200 if draft else 404, draft or {"error": "session not found"})
        return True
    if len(parts) == 5 and parts[3] == "attachments":
        media = sessions.get_media(parts[2], parts[4])
        if media is None:
            handler._json(404, {"error": "attachment not found"})
            return True
        media_type, content = media
        handler.send_response(200)
        handler.send_header("Content-Type", media_type)
        handler.send_header("Content-Length", str(len(content)))
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Cache-Control", "private, max-age=3600")
        handler.end_headers()
        handler.wfile.write(content)
        return True
    if len(parts) != 3 and not (len(parts) == 4 and parts[3] in ("messages", "briefs")):
        return False
    session = sessions.get(parts[2])
    if session is None:
        handler._json(404, {"error": "session not found"})
    else:
        if len(parts) == 3 or parts[3] == "messages":
            restore_reply_times(sessions.root / "replies" / parts[2], session.get("messages", []))
        key = parts[3] if len(parts) == 4 else None
        result = session if key is None else {key: session.get(key, [])}
        if tasks and key == "messages" and session.get("project_id") and session.get("id") != DOT_SESSION:
            try:
                items = tasks.work.session_records(session["project_id"], parts[2], result[key])
            except (OSError, RuntimeError):
                handler._json(503, {"error": "项目状态暂时无法读取，请稍后重试"})
                return True
            if items:
                result["work"] = items
        handler._json(200, result)
    return True


def session_message_post(handler: Any, sessions: SessionStore, session_id: str, *, draft=False, work=None) -> None:
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if not 0 <= length <= MAX_MESSAGE_BODY:
            handler.close_connection = True
            handler._json(413, {"error": "消息内容过大"})
            return
        payload = json.loads(handler.rfile.read(length) or b"{}")
        if not isinstance(payload, dict):
            raise ValueError("消息格式无效")
        if draft:
            saved = sessions.save_draft(session_id, payload)
            handler._json(200 if saved else 404, saved or {"error": "session not found"})
            return
        text = str(payload.get("text") or "").strip()
        text.encode("utf-8")
        attachments = parse_attachments(payload.get("attachments", []))
        target = payload.get("submitDraft")
        if target is not None and (work is None or set(payload) != {"requestId", "draftVersion", "submitDraft"}):
            raise ValueError("发送已存草稿不能同时覆盖消息或附件")
        if not text and not attachments and target is None:
            raise ValueError("text 不能为空")
    except DraftConflict as exc:
        handler._json(409, {"error": str(exc)})
        return
    except OSError:
        handler._json(500, {"error": "保存草稿失败"})
        return
    except ValueError as exc:
        handler._json(400, {"error": str(exc)[:240]})
        return
    try:
        message = sessions.add_message(
            session_id, str(payload.get("role") or "user"), text, attachments,
            access_mode=payload.get("access_mode"), request_id=payload.get("requestId"),
            draft_version=payload.get("draftVersion"), submit_draft=target,
        )
    except ValueError as exc:
        handler._json(409, {"error": str(exc)})
        return
    except OSError:
        handler._json(500, {"error": "保存消息失败"})
        return
    if message and message.get("pendingWork"):
        message = dict(message)
        work.schedule_message(session_id, message["id"])
    handler._json(201 if message else 404, message or {"error": "session not found"})


def session_worker_form_post(handler: Any, sessions: SessionStore, session_id: str, form_id: str) -> None:
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if not 0 < length <= MAX_FORM_BODY:
            handler.close_connection = True
            handler._json(400, {"error": "Worker 表单内容过大或为空。"})
            return
        payload = json.loads(handler.rfile.read(length))
        if not isinstance(payload, dict) or set(payload) != {"values"}:
            raise ValueError("Worker 表单提交需要 values。")
        if not FORM_ID.fullmatch(form_id) or not sessions.has_worker_form(session_id, form_id):
            handler._json(404, {"error": "当前会话中找不到这张 Worker 表单。"})
            return
        saved = save_worker_form(sessions.root, session_id, form_id, payload["values"])
    except WorkerFormAlreadySaved as exc:
        handler._json(409, {"error": str(exc)})
    except ValueError as exc:
        handler._json(400, {"error": str(exc)[:240]})
    except OSError:
        handler._json(500, {"error": "保存 Worker 草稿失败。"})
    else:
        handler._json(200, {"form": saved})


def projects_get(handler: Any, sessions: SessionStore) -> None:
    handler._json(200, {"projects": sessions.list_projects()})


def workflow_get(handler: Any, path: str, manager: Any = None) -> bool:
    registry = _catalog(manager)
    if path == "/workflows":
        handler._json(200, {"workflows": registry.list(), "errors": registry.errors})
        return True
    if not path.startswith("/workflows/"):
        return False
    parts = path.split("/")
    item = registry.get(parts[2])
    if item is None:
        handler._json(404, {"error": "workflow not found"})
        return True
    if len(parts) == 3:
        handler._json(200, item)
        return True
    if len(parts) == 4 and parts[3] == "runs":
        runs = manager.list_runs(1000) if manager is not None else []
        runs = [run for run in runs if str(run.get("id", "")).startswith(f"{item['id']}-")]
        handler._json(200, {"workflow": item, "runs": runs})
        return True
    handler._json(404, {"error": "workflow route not found"})
    return True


def inventory_get(handler: Any, sessions: SessionStore, path: str, manager: Any = None) -> bool:
    if memory_get(handler, path, sessions):
        return True
    if project_development_route(handler, path, manager, sessions):
        return True
    if deployment_get(handler, path, getattr(manager, "project_tasks", None)):
        return True
    if project_source_get(handler, path, getattr(manager, "project_tasks", None)):
        return True
    if (previews := getattr(manager, "project_previews", None)) is not None and versions_get(handler, path, previews):
        return True
    if path == "/workspace" and manager is not None:
        tasks = getattr(manager, "project_tasks", None) or ProjectTasks(manager, sessions)
        inventory = workspace_inventory(sessions, manager, tasks)
        if getattr(manager, "run_insights", None):
            inventory["capabilities"]["runDiagnostics"] = True
        if (service := getattr(manager, "project_workspace", None)) and service.available(handler):
            inventory["capabilities"]["projectWorkspace"] = True
            inventory["capabilities"]["workerSpaces"] = True
            service.services.inventory(inventory["projects"])
        handler._json(200, inventory)
        return True
    lab = getattr(manager, "workflow_lab", None)
    if lab is not None and lab_get(handler, path, lab, _catalog(manager)):
        return True
    if workflow_get(handler, path, manager):
        return True
    if path == "/workflow-templates":
        catalog = [dict(item, enabled=_workflow_available(item, manager)) for item in _catalog(manager).list()]
        handler._json(200, {"templates": workflow_templates(catalog)})
        return True
    if path == "/sessions":
        if manager is not None:
            sessions.sync_runs(manager.list_runs())
        handler._json(200, {"sessions": sessions.list_sessions(display_names=True)})
        return True
    if path == "/projects":
        projects_get(handler, sessions)
        return True
    if path == "/resources" and manager is not None:
        from .run_resources_report import report

        handler._json(200, report(manager))
        return True
    return False


def inventory_post(handler: Any, sessions: SessionStore, path: str, manager: Any = None,
                   *, default_access_mode: str = "workspace") -> bool:
    if memory_post(handler, path, sessions):
        return True
    if project_development_route(handler, path, manager, sessions, write=True):
        return True
    if project_task_post(handler, path, getattr(manager, "project_tasks", None)):
        return True
    if deployment_post(handler, path, getattr(manager, "project_tasks", None)):
        return True
    parts = path.strip("/").split("/")
    if project_management_post(handler, sessions, manager, parts):
        return True
    if len(parts) == 3 and parts[0] == "projects" and parts[2] == "previews":
        _project_preview_post(handler, getattr(manager, "project_previews", None), parts[1])
        return True
    if len(parts) == 3 and parts[0] == "projects" and parts[2] in ("source", "tasks"):
        _project_maintenance_post(handler, sessions, manager, parts[1], parts[2])
        return True
    if len(parts) == 3 and parts[0] == "sessions" and parts[2] == "navigation" and parts[1] != "dot":
        try:
            data = _preference_request(handler, "无效的会话操作")
            action = data.get("action")
            if action == "rename" and isinstance(data.get("title"), str) and data["title"].strip():
                saved = sessions.update_title(parts[1], data["title"])
            elif action == "archive":
                saved = sessions.archive(parts[1])
            elif action == "restore":
                saved = sessions.restore(parts[1])
            elif action == "delete":
                saved = sessions.remove(parts[1])
            else:
                raise ValueError("无效的会话操作")
            handler._json(200 if saved else 404, {"saved": bool(saved)})
        except ValueError as exc:
            handler._json(400, {"error": str(exc)})
        except OSError:
            handler._json(503, {"error": "无法保存会话导航修改"})
        return True
    if path == "/sessions/dot":
        if handler.headers.get("Content-Length", "0") != "0":
            try:
                if _preference_request(handler, "无效的 Dot 会话请求"):
                    raise ValueError("Dot 会话不需要参数")
            except ValueError as exc:
                handler._json(400, {"error": str(exc)})
                return True
        item = sessions.create("你的 Dot", "dot", "你的 Dot", personal=True, access_mode=default_access_mode)
        handler._json(200, {key: item[key] for key in ("id", "title", "access_mode", "workflow_id", "run_ids")})
        return True
    lab = getattr(manager, "workflow_lab", None)
    registry = _catalog(manager)
    if lab is not None and lab_post(handler, path, lab, registry, browser_request=session_browser_request):
        return True
    if path.startswith("/runs/") and path.endswith(("/pause", "/resume")):
        run_id = path.split("/")[2]
        action = path.rsplit("/", 1)[-1]
        try:
            options = {}
            if action == "resume":
                length = int(handler.headers.get("Content-Length", "0"))
                from .run_continuation import resume_parameters
                options = resume_parameters(json.loads(handler.rfile.read(length) or b"{}"))
            result = getattr(manager, action)(run_id, **options) if manager is not None else None
        except (ValueError, RuntimeError) as exc:
            handler._json(400, {"error": str(exc)[:240]})
            return True
        if result is None:
            handler._json(404, {"error": "run not found"})
        elif result is False:
            handler._json(409, {"error": "run is already active or cannot be resumed"})
        else:
            handler._json(200, {"id": run_id, action: True})
        return True
    if path.startswith("/workflows/") and path.endswith("/run"):
        item = registry.get(path.split("/")[2])
        if item is None:
            handler._json(404, {"error": "workflow not found"})
            return True
        if not item.get("enabled", True):
            handler._json(409, {"error": "workflow is disabled"})
            return True
        length = int(handler.headers.get("Content-Length", "0"))
        try:
            payload = json.loads(handler.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            handler._json(400, {"error": "invalid json"})
            return True
        goal = str(payload.get("goal") or payload.get("inputs", {}).get("goal") or "")
        if not goal.strip():
            handler._json(400, {"error": "goal is required"})
            return True
        if manager is None:
            handler._json(503, {"error": "run manager unavailable"})
            return True
        try:
            options = start_options(payload)
            started = manager.start(item["id"], goal, **options)
        except ValueError as exc:
            handler._json(400, {"error": str(exc)[:240]})
            return True
        handler._json(202, started)
        return True
    if len(parts) == 3 and parts[0] == "workflows" and parts[2] in ("enable", "disable"):
        if not session_browser_request(handler):
            reject_mutation_request(handler, 403, "跨站请求不能更改工作流")
            return True
        if handler.headers.get("Content-Length", "0") != "0":
            handler.close_connection = True
        item = registry.set_enabled(parts[1], parts[2] == "enable")
        handler._json(200 if item else 404, item or {"error": "workflow not found"})
        return True
    if path == "/workflows/install":
        length = int(handler.headers.get("Content-Length", "0"))
        try:
            payload = json.loads(handler.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            handler._json(400, {"error": "invalid json"})
            return True
        try:
            item = registry.install(str(payload.get("source") or ""), bool(payload.get("force")))
        except (OSError, ValueError) as exc:
            handler._json(400, {"error": str(exc)[:240]})
            return True
        handler._json(201, item)
        return True
    if path.startswith("/workflow-templates/"):
        save_template(handler, registry, path.rsplit("/", 1)[1])
        return True
    if path != "/projects":
        return False
    length = int(handler.headers.get("Content-Length", "0"))
    try:
        payload = json.loads(handler.rfile.read(length) or b"{}")
        if not isinstance(payload, dict):
            raise ValueError("无效的项目设置")
    except ValueError:
        handler._json(400, {"error": "invalid json"})
        return True
    if configured_project_post(handler, manager, payload):
        return True
    try:
        handler._json(201, sessions.create_project(str(payload.get("name") or "")))
    except ValueError as exc:
        handler._json(400, {"error": str(exc)})
    return True


def _project_preview_post(handler, previews, project_id):
    if not session_browser_request(handler):
        handler.close_connection = True
        handler._json(403, {"error": "此操作只接受本机 ForChat 页面请求"})
        return
    if previews is None:
        handler.close_connection = True
        handler._json(503, {"error": "项目预览暂不可用"})
        return
    try:
        data = _preference_request(handler, "无效的项目预览请求")
        if set(data) != {"commit", "action"}:
            raise ValueError("请选择一个固定的 Git 提交和预览操作")
        handler._json(200, previews.change(project_id, data["commit"], data["action"]))
    except LookupError as exc:
        handler._json(404, {"error": str(exc)})
    except (OSError, RuntimeError, ValueError, TimeoutExpired) as exc:
        handler._json(400, {"error": str(exc)[:240]})


def _project_maintenance_post(handler, sessions, manager, project_id, action):
    if not session_browser_request(handler):
        handler._json(403, {"error": "此操作只接受本机 ForChat 页面请求"})
        return
    if manager is None:
        handler._json(503, {"error": "运行服务暂不可用"})
        return
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if not 0 < length <= 32_768:
            handler.close_connection = True
            raise ValueError("无效的项目请求")
        payload = json.loads(handler.rfile.read(length))
        tasks = getattr(manager, "project_tasks", None) or ProjectTasks(manager, sessions)
        required = "source" if action == "source" else "goal"
        if not isinstance(payload, dict) or set(payload) != {required} or not isinstance(payload[required], str):
            raise ValueError("请提供有效的项目目录或任务要求")
        if action == "source":
            result = tasks.bind(project_id, payload["source"])
        else:
            result = tasks.submit(project_id, payload["goal"])
    except (OSError, RuntimeError, ValueError) as exc:
        handler._json(400, {"error": str(exc)[:240]})
        return
    handler._json(200 if action == "source" else 202, result)
