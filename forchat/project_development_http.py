"""Owner-only access to project requirements and Git history."""
from __future__ import annotations

from subprocess import TimeoutExpired
from threading import Lock
from urllib.parse import parse_qs, unquote, urlsplit

from .project_workspace import workspace_http
from .session_request import preference_request
from .trigger_rule_http import local_trigger_client

_service_lock = Lock()


def _requirements(manager, sessions):
    from .project_requirements import ProjectRequirements

    with _service_lock:
        service = getattr(manager, "project_requirements", None)
        if service is None:
            service = manager.project_requirements = ProjectRequirements(manager, sessions)
        return service


def _integer(query, key, default, maximum):
    items = query.get(key, [str(default)])
    if (len(items) != 1 or not items[0].isascii() or not items[0].isdigit()
            or len(items[0]) > 6 or int(items[0]) > maximum):
        raise ValueError("Git 历史分页参数无效")
    return int(items[0])


def _git_history(handler, manager, sessions, project_id, checkout=None):
    from .project_git_history import project_git_changes, project_git_history

    query = parse_qs(urlsplit(handler.path).query, keep_blank_values=True, max_num_fields=8)
    if checkout is not None and set(query) & {"runId", "allBranches", "ref"}:
        raise ValueError("Worker 历史仅展示当前工作树的提交。")
    if "commit" in query:
        if set(query) - {"commit", "runId", "file"} or any(len(v) != 1 or not v[0] for v in query.values()):
            raise ValueError("Git 提交详情查询参数无效")
        return project_git_changes(project_id, manager, sessions, query["commit"][0],
                                   run_id=query.get("runId", [None])[0], file=query.get("file", [None])[0],
                                   checkout=checkout)
    refs = query.get("ref", [""])
    runs = query.get("runId", [])
    fields = {"ref", "limit", "offset", "runId", "allBranches"}
    branches = query.get("allBranches", ["0"])
    if len(refs) != 1 or len(runs) > 1 or branches not in (["0"], ["1"]) or set(query) - fields:
        raise ValueError("Git 历史查询参数无效")
    limit = _integer(query, "limit", 40, 100)
    if limit == 0:
        raise ValueError("Git 历史分页参数无效")
    return project_git_history(project_id, manager, sessions, ref=refs[0] or None,
                               limit=limit, offset=_integer(query, "offset", 0, 100_000),
                               run_id=runs[0] if runs else None, all_branches=branches == ["1"], checkout=checkout)


def project_development_route(handler, path, manager, sessions, *, write=False) -> bool:
    parts = path.strip("/").split("/")
    if len(parts) in (4, 5) and parts[0] == "projects" and parts[2] == "workspace":
        return workspace_http(handler, getattr(manager, "project_workspace", None), parts[1], parts[-1], write,
                              space_id=parts[3] if len(parts) == 5 else None, history=_git_history)
    if len(parts) != 3 or parts[0] != "projects" or parts[2] not in ("requirements", "git-history"):
        return False
    if write and parts[2] != "requirements":
        return False
    if not local_trigger_client(handler, action="管理项目开发记录"):
        if write:
            handler.close_connection = True
        return True
    if manager is None:
        handler._json(503, {"error": "项目服务暂不可用"})
        return True
    project_id = unquote(parts[1])
    try:
        if parts[2] == "git-history":
            result = _git_history(handler, manager, sessions, project_id)
        elif write:
            if preference_request(handler, "无效的需求整理请求", maximum=1024):
                raise ValueError("需求整理不接受额外参数")
            result = _requirements(manager, sessions).start(project_id)
        else:
            result = _requirements(manager, sessions).inventory(project_id)
    except LookupError:
        handler._json(404, {"error": "项目不存在"})
    except ValueError as exc:
        handler._json(400, {"error": str(exc)[:240]})
    except (OSError, RuntimeError, TimeoutExpired):
        handler._json(503, {"error": "暂时无法读取或整理项目开发记录"})
    else:
        handler._json(202 if write else 200, result)
    return True
