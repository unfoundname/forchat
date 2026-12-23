"""Write path for agent-edited workflow templates."""
from __future__ import annotations

import json
import re
from typing import Any

SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")


def save_template(handler: Any, catalog: Any, template_id: str) -> None:
    if not SAFE_ID.match(template_id):
        handler._json(400, {"error": "invalid template id"})
        return
    length = int(handler.headers.get("Content-Length", "0"))
    try:
        payload = json.loads(handler.rfile.read(length) or b"{}")
    except json.JSONDecodeError:
        handler._json(400, {"error": "invalid json"})
        return
    workflow = payload.get("workflow", payload)
    if not isinstance(workflow, dict) or not isinstance(workflow.get("workers"), dict):
        handler._json(400, {"error": "workflow.workers must be an object"})
        return
    target = catalog.builtin_root / template_id / "workflow.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(target)
    catalog.reload()
    root = catalog.builtin_root.parent.parent
    handler._json(200, {"id": template_id, "saved": True, "path": str(target.relative_to(root)).replace("\\", "/")})
