"""Project identity management and scoped maintenance repair endpoints."""
from __future__ import annotations

from .project_retry import retry_project_run
from .session_request import preference_request, reject_mutation_request, session_browser_request


def project_management_post(handler, sessions, manager, parts) -> bool:
    if parts[0] != "projects":
        return False
    if len(parts) == 3 and parts[2] == "navigation":
        _navigation(handler, sessions, parts[1], manager)
        return True
    if len(parts) == 5 and parts[2] == "runs" and parts[4] in ("retry", "review"):
        _run_action(handler, getattr(manager, "project_tasks", None), parts[1], parts[3], parts[4])
        return True
    return False


def _navigation(handler, sessions, project_id, manager):
    if not session_browser_request(handler):
        reject_mutation_request(handler, 403, "跨站请求不能修改项目")
        return
    try:
        data = preference_request(handler, "无效的项目管理请求")
        action = data.get("action")
        if set(data) != ({"action", "name"} if action == "rename" else {"action"}):
            raise ValueError("无效的项目管理操作")
        saved = sessions.update_project(project_id, action, data.get("name"))
        if saved and action == "archive":
            if workspace := getattr(manager, "project_workspace", None):
                workspace.release(project_id)
            if deployment := getattr(getattr(manager, "project_tasks", None), "deployment", None):
                deployment.revoke(project_id, archive=True)
    except ValueError as exc:
        handler._json(400, {"error": str(exc)})
        return
    except OSError:
        handler._json(500, {"error": "保存项目管理修改失败"})
        return
    handler._json(200 if saved else 404, saved or {"error": "项目不存在"})


def _run_action(handler, tasks, project_id, run_id, action):
    maximum = 16_384
    if not session_browser_request(handler):
        reject_mutation_request(handler, 403, "跨站请求不能更改项目运行", maximum=maximum)
        return
    if tasks is None:
        reject_mutation_request(handler, 503, "项目运行服务暂不可用", maximum=maximum)
        return
    try:
        data = preference_request(handler, "无效的项目运行请求", maximum=maximum)
        if action == "review":
            handler._json(200, tasks.work.approve(project_id, run_id, data))
            return
        if "requestId" not in data or set(data) - {"requestId", "feedback"}:
            raise ValueError("需要提供重试请求 ID")
        result = retry_project_run(tasks, project_id, run_id, feedback=data.get("feedback", ""),
                                   request_id=data["requestId"])
    except LookupError as exc:
        handler._json(404, {"error": str(exc)})
        return
    except ValueError as exc:
        handler._json(409, {"error": str(exc)[:240]})
        return
    except (OSError, RuntimeError):
        handler._json(503, {"error": "暂时无法处理项目任务"})
        return
    handler._json(202, result)
