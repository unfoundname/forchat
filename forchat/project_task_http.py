"""Start a project task from the exact requirements and originals reviewed in the UI."""
from __future__ import annotations

from .project_submission import submit_task as _start
from .project_task_draft import project_task_draft
from .project_work import WorkConflict
from .session_request import preference_request, reject_mutation_request, session_browser_request


def project_task_post(handler, path: str, tasks) -> bool:
    parts = path.strip("/").split("/")
    if len(parts) != 3 or parts[0] != "projects" or parts[2] not in ("task-draft", "task-start"):
        return False
    draft = parts[2] == "task-draft"
    maximum = 80_000
    if not session_browser_request(handler):
        reject_mutation_request(handler, 403, "跨站请求不能提交项目任务", maximum=maximum)
        return True
    if tasks is None:
        reject_mutation_request(handler, 503, "项目运行服务暂不可用", maximum=maximum)
        return True
    try:
        payload = preference_request(handler, "无效的任务卡", maximum=maximum)
        if draft:
            if "action" in payload:
                result = {"work": tasks.work.change(parts[1], payload)}
            else:
                persist = payload.pop("persist", False)
                if type(persist) is not bool:
                    raise ValueError("提议保存选项无效")
                links = {key: payload.pop(key) for key in ("revisionOf", "parentWork") if key in payload}
                if links and not persist:
                    raise ValueError("来源关系需要随提议保存")
                result = project_task_draft(tasks, parts[1], payload)
                if persist:
                    result["work"] = tasks.work.record(parts[1], payload, result, links)
        elif "workId" in payload:
            result = tasks.work.start(parts[1], payload)
        else:
            result = _start(tasks, parts[1], payload)
    except WorkConflict as exc:
        handler._json(409, {"error": str(exc)[:240]})
        return True
    except LookupError as exc:
        handler._json(404, {"error": str(exc)})
    except ValueError as exc:
        handler._json(400, {"error": str(exc)[:240]})
    except (OSError, RuntimeError):
        handler._json(503, {"error": "暂时无法从会话生成任务草稿，请重试" if draft else "暂时无法提交任务，请重试"})
    else:
        handler._json(200 if draft else 202, result)
    return True
