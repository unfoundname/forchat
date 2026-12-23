"""HTTP adapters for desktop workflow authoring and evaluation."""
from __future__ import annotations

import json
import shutil
from urllib.parse import quote, unquote

from .session_request import reject_mutation_request
from .template_inventory import portable_workflow_definition, workflow_worker_detail
from .workflow_revision import WorkflowRevisionConflict, revise_workflow_node, revision_history


_MAX_REQUEST_BYTES = 65_536


def lab_get(handler, path, lab, registry) -> bool:
    if path == "/workflows/reusable-workers":
        handler._json(200, {"workers": lab.reusable()})
        return True
    parts = path.strip("/").split("/")
    if len(parts) < 3 or parts[0] != "workflows" or parts[2] not in ("validation", "evaluations", "nodes", "definition", "history"):
        return False
    workflow = unquote(parts[1])
    item = registry.get(workflow)
    if item is None:
        handler._json(404, {"error": "workflow not found"})
        return True
    try:
        if parts[2:] == ["history"]:
            handler._json(200, revision_history(registry, item))
            return True
        if parts[2:] == ["definition"]:
            handler._json(200, portable_workflow_definition(item))
            return True
        if parts[2] == "nodes" and len(parts) == 4:
            try:
                handler._json(200, workflow_worker_detail(item, unquote(parts[3])))
            except KeyError:
                handler._json(404, {"error": "workflow node not found"})
            return True
        if len(parts) == 3 and parts[2] == "validation":
            handler._json(200, lab.info(item))
            return True
        if parts[2:] == ["evaluations"]:
            # A history read must not instantiate plugins or model tools.
            handler._json(200, {"jobs": lab.list(workflow)})
            return True
        if parts[2] == "evaluations" and len(parts) == 4:
            result = lab.result(workflow, parts[3])
            handler._json(200 if result else 404, result or {"error": "evaluation not found"})
            return True
        if (len(parts) == 8 and parts[2] == "evaluations" and parts[4] == "files"
                and all(p.isascii() and p.isdigit() for p in parts[5:])):
            target = lab.file(workflow, parts[3], *(int(p) for p in parts[5:]))
            if target is not None:
                with target.open("rb") as stream:
                    handler.send_response(200)
                    handler.send_header("Content-Type", "application/octet-stream")
                    handler.send_header("Cache-Control", "private, no-store")
                    handler.send_header("X-Content-Type-Options", "nosniff")
                    handler.send_header("Content-Length", str(target.stat().st_size))
                    handler.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(target.name)}")
                    handler.end_headers()
                    shutil.copyfileobj(stream, handler.wfile)
                return True
    except (BrokenPipeError, ConnectionResetError):
        return True
    except (OSError, ValueError) as exc:
        handler._json(400, {"error": str(exc)})
        return True
    handler._json(404, {"error": "evaluation route or file not found"})
    return True


def lab_post(handler, path, lab, registry, *, browser_request) -> bool:
    parts = path.strip("/").split("/")
    create = path == "/workflows/create"
    evaluate = len(parts) == 3 and parts[0] == "workflows" and parts[2] == "evaluations"
    draft = len(parts) == 5 and parts[0] == "workflows" and parts[2] == "nodes" and parts[4] == "draft"
    if not create and not evaluate and not draft:
        return False
    if not browser_request(handler):
        message = "跨站请求不能启动评测" if evaluate else "跨站请求不能修改工作流"
        reject_mutation_request(handler, 403, message, maximum=_MAX_REQUEST_BYTES)
        return True
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if not 0 < length <= _MAX_REQUEST_BYTES:
            raise ValueError("invalid request body length")
        payload = json.loads(handler.rfile.read(length))
        if not isinstance(payload, dict):
            raise ValueError("expected JSON object")
        if create:
            if set(payload) - {"id", "name", "preset", "reuse", "requirement", "source_id"}:
                raise ValueError("unknown draft options")
            reuse = payload.get("reuse", [])
            if not isinstance(reuse, list) or any(not isinstance(name, str) for name in reuse):
                raise ValueError("reuse must be an array of worker names")
            if "source_id" in payload:
                source = payload["source_id"]
                item = registry.get(source) if isinstance(source, str) else None
                if item is None or reuse or "preset" in payload:
                    raise ValueError("请选择已有工作流或脚手架中的一种")
                requirement = payload.get("requirement")
                if not isinstance(requirement, str) or not 0 < len(requirement.strip()) <= 12000:
                    raise ValueError("工作流要求应为 1 至 12000 个字符")
                entry = portable_workflow_definition(item)["entry"]
                node = workflow_worker_detail(item, entry)
                revision = revise_workflow_node(registry, item, entry, {
                    "raw": node["raw"], "baseDigest": node["baseDigest"],
                    "roleText": node["effective"]["role"] + "\n\n工作流要求\n" + requirement.strip(),
                }, draft_id=payload.get("id"), draft_name=payload.get("name"))
                handler._json(201, registry.get(revision["id"]))
                return True
            library = {worker["name"]: worker["cases"] for worker in lab.reusable()
                       if worker["standalone"] and worker["cases"]} if reuse else {}
            if any(name not in library for name in reuse):
                raise ValueError("selected worker has no reusable cases")
            created = registry.create_draft(payload.get("id"), payload.get("name"),
                                            payload.get("preset", "starter"), lab.library,
                                            {name: library[name] for name in reuse}, payload.get("requirement", ""))
            handler._json(201, created)
        else:
            item = registry.get(unquote(parts[1]))
            if item is None:
                handler._json(404, {"error": "workflow not found"})
            elif draft:
                try:
                    handler._json(201, revise_workflow_node(registry, item, unquote(parts[3]), payload))
                except KeyError:
                    handler._json(404, {"error": "workflow node not found"})
            else:
                handler._json(202, lab.start(item, payload))
    except (FileExistsError, RuntimeError, WorkflowRevisionConflict) as exc:
        handler._json(409, {"error": str(exc)})
    except (OSError, ValueError) as exc:
        handler._json(400, {"error": str(exc)})
    return True
