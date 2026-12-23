"""Local owner HTTP routes for explicit project deployment operations."""
from threading import Lock

from .project_deploy import DeploymentConflict, ProjectDeployments
from .trigger_http import _read_json
from .trigger_rule_http import local_trigger_client

_CREATE_LOCK = Lock()


def _service(tasks):
    if tasks is None:
        raise RuntimeError("项目部署服务暂不可用。")
    with _CREATE_LOCK:
        if not hasattr(tasks, "deployment"):
            tasks.deployment = ProjectDeployments(tasks)
        return tasks.deployment


def _handle(handler, path: str, tasks, *, writing=False) -> bool:
    parts = path.strip("/").split("/")
    if parts[:1] != ["projects"] or parts[2:3] != ["deployment"] or len(parts) not in (3, 4):
        return False
    # Consume only the bounded request body before rejecting; closing an unread
    # POST on Windows can reset the socket before the requester sees the 403.
    body = _read_json(handler, max_bytes=8192) if writing else None
    if writing and body is None:
        return True
    if not local_trigger_client(handler, action="管理项目部署"):
        handler.close_connection = writing
        return True
    try:
        service = _service(tasks)
        project = parts[1]
        if not writing and len(parts) == 3:
            handler._json(200, service.state(project))
        elif not writing and parts[3] == "networks":
            handler._json(200, service.networks(project))
        elif writing:
            if len(parts) == 3:
                handler._json(200, service.configure(project, body))
            elif parts[3] in ("probe", "status") and not body:
                handler._json(200, service.probe(project, parts[3]))
            elif parts[3] == "discover" and set(body) == {"interface"}:
                handler._json(200, service.discover(project, body["interface"]))
            elif parts[3] == "renew" and not body:
                handler._json(200, service.renew(project))
            elif parts[3] == "receive" and "entry" in body and not set(body) - {
                "entry", "port", "health", "desktop", "transport", "interface"
            }:
                handler._json(200, service.receive(project, **body))
            elif parts[3] == "revoke" and not body:
                handler._json(200, service.revoke(project))
            elif parts[3] == "decision" and set(body) == {"invitation", "decision"}:
                handler._json(200, service.decide(project, **body))
            elif parts[3] == "desktop" and (set(body) == {"operation", "mode"} if body.get("operation") == "request"
                                             else set(body) == {"operation", "invitation"}):
                handler._json(200, service.desktop(project, **body))
            elif parts[3] == "detach" and set(body) == {"host"}:
                handler._json(200, service.detach(project, body["host"]))
            elif parts[3] == "publish" and set(body) in ({"versionId"}, {"versionId","artifactIndex"}):
                handler._json(202, {"id": service.start(project, "publish", body["versionId"], body.get("artifactIndex"))})
            elif parts[3] in ("rollback", "start", "stop", "restart") and not body:
                handler._json(202, {"id": service.start(project, parts[3])})
            else:
                handler._json(400, {"error": "无法识别部署操作或缺少版本。"})
        else:
            handler._json(404, {"error": "未找到部署接口。"})
    except LookupError as exc:
        handler._json(404, {"error": str(exc)})
    except DeploymentConflict as exc:
        handler._json(409, {"error": str(exc)})
    except ValueError as exc:
        handler._json(400, {"error": str(exc)})
    except (OSError, RuntimeError):
        handler.close_connection = writing
        handler._json(503, {"error": "项目部署服务暂不可用。"})
    return True


def deployment_get(handler, path: str, tasks) -> bool:
    return _handle(handler, path, tasks)


def deployment_post(handler, path: str, tasks) -> bool:
    return _handle(handler, path, tasks, writing=True)
