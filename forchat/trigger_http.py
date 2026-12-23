"""HTTP edge for browser/server plugins and the pet agent inbox."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .event_schema import MAX_PAYLOAD_BYTES
from .plugin_runtime import change_grants, ensure_started, snapshot
from .plugin_runtime import restart as restart_plugin
from .plugin_runtime import set_policy as set_plugin_policy
from .plugin_runtime import start as start_plugin
from .plugin_runtime import stop as stop_plugin
from .trigger_rule_http import (
    local_trigger_client,
    public_event,
    recent_activity,
    rule_error,
    rule_get,
    rule_post,
)
from .trigger_service import TriggerBackpressure, TriggerService


def _plugin_authorized(handler: Any) -> bool:
    expected = os.environ.get("FORCHAT_PLUGIN_TOKEN", "")
    if not expected:
        return True
    return handler.headers.get("X-ForChat-Token", "") == expected


def _read_json(handler: Any, *, max_bytes: int = MAX_PAYLOAD_BYTES) -> dict[str, Any] | None:
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if not 0 <= length <= max_bytes:
            handler.close_connection = True
            handler._json(413, {"error": "request body is too large"})
            return None
        payload = json.loads(handler.rfile.read(length) or b"{}")
    except (UnicodeError, ValueError):
        handler._json(400, {"error": "invalid json"})
        return None
    if not isinstance(payload, dict):
        handler._json(400, {"error": "JSON object required"})
        return None
    return payload


def trigger_get(handler: Any, path: str, service: TriggerService) -> bool:
    if rule_get(handler, path, service, _plugin_authorized):
        return True
    if path == "/plugins/policy":
        runtime = ensure_started()
        handler._json(200, runtime.snapshot()["policy"])
        return True
    if path == "/agent":
        handler._json(200, {"agent": service.store.agent(), "events": recent_activity(service, 20)})
        return True
    if path == "/triggers/events":
        handler._json(200, {"events": recent_activity(service, 50)})
        return True
    if path == "/plugins/catalog/manifests":
        if local_trigger_client(handler, action="查看插件清单"):
            # Reading the workbench inventory never loads a plugin entry point.
            from .plugin_inventory import plugin_inventory
            handler._json(200, {"plugins": plugin_inventory(service.registry, service.store, snapshot())})
        return True
    if path == "/plugins":
        runtime = ensure_started()
        handler._json(200, {
            "plugins": service.store.plugins(),
            "manifests": {item["id"]: item for item in service.registry.list()},
            "runtime": runtime.snapshot(),
        })
        return True
    if path.startswith("/plugins/") and path.count("/") == 2:
        plugin_id = path.rsplit("/", 1)[1]
        manifest = service.registry.get(plugin_id)
        handler._json(200 if manifest else 404, {"id": plugin_id, "manifest": manifest,
                                                 "settings": service.store.plugin(plugin_id)})
        return True
    return False


def trigger_post(handler: Any, path: str, service: TriggerService) -> bool:
    if rule_post(handler, path, service, _read_json):
        return True
    if path == "/plugins/policy":
        payload = _read_json(handler)
        if payload is None:
            return True
        permissions = payload.get("permissions")
        if not isinstance(permissions, list) or any(not isinstance(item, str) for item in permissions):
            handler._json(400, {"error": "permissions must be a list of strings"})
            return True
        try:
            allowed = set_plugin_policy(set(permissions))
        except PermissionError as exc:
            handler._json(400, {"error": str(exc)[:240]})
            return True
        service.store.set_setting("plugin_allowed_permissions", json.dumps(sorted(allowed)))
        handler._json(200, {"allowed_permissions": sorted(allowed)})
        return True
    if path == "/plugins/register":
        payload = _read_json(handler)
        if payload is None:
            return True
        try:
            manifest = service.registry.register(payload)
        except ValueError as exc:
            handler._json(400, {"error": str(exc)[:240]})
            return True
        handler._json(201, {"manifest": manifest})
        return True
    if path == "/plugins/install":
        payload = _read_json(handler)
        if payload is None:
            return True
        source = payload.get("path")
        url = payload.get("url")
        if url is not None:
            if not isinstance(url, str):
                handler._json(400, {"error": "url must be a string"})
                return True
            try:
                checksum = payload.get("sha256")
                if checksum is not None and not isinstance(checksum, str):
                    handler._json(400, {"error": "sha256 must be a string"})
                    return True
                manifest = service.registry.install_url(url, checksum)
            except ValueError as exc:
                handler._json(400, {"error": str(exc)[:300]})
                return True
            handler._json(201, {"manifest": manifest})
            return True
        if not isinstance(source, str) or not source.strip():
            handler._json(400, {"error": "path or url is required"})
            return True
        try:
            source_path = Path(source).expanduser()
            manifest = (
                service.registry.install_archive(source_path)
                if source_path.is_file() and source_path.suffix.lower() == ".zip"
                else service.registry.install(source_path)
            )
        except ValueError as exc:
            handler._json(400, {"error": str(exc)[:300]})
            return True
        handler._json(201, {"manifest": manifest})
        return True
    if path.startswith("/plugins/") and path.count("/") == 3 and path.endswith(("/grant", "/revoke")):
        if not local_trigger_client(handler, action="管理插件权限", rejected_body_limit=MAX_PAYLOAD_BYTES):
            return True
        payload = _read_json(handler)
        if payload is None:
            return True
        plugin_id = path.split("/")[2]
        permissions = payload.get("permissions")
        if not isinstance(permissions, list) or any(not isinstance(item, str) for item in permissions):
            handler._json(400, {"error": "permissions must be a list of strings"})
            return True
        add = path.endswith("/grant")
        try:
            ok = change_grants(service.store, plugin_id, set(permissions), grant=add)
        except (OSError, RuntimeError, ValueError) as exc:
            handler._json(400, {"error": str(exc)[:240]})
            return True
        field = "granted" if add else "revoked"
        handler._json(200 if ok else 404, {"id": plugin_id, field: ok})
        return True
    if path.startswith("/plugins/") and path.count("/") == 3 and path.endswith(("/start", "/stop", "/restart")):
        if not local_trigger_client(handler, action="管理运行插件", rejected_body_limit=MAX_PAYLOAD_BYTES):
            return True
        if _read_json(handler) is None:
            return True
        plugin_id = path.split("/")[2]
        action = path.rsplit("/", 1)[-1]
        fn = {"start": start_plugin, "stop": stop_plugin, "restart": restart_plugin}[action]
        try:
            ok = fn(plugin_id)
        except PermissionError as exc:
            handler._json(403, {"id": plugin_id, "error": str(exc)[:300]})
            return True
        except (RuntimeError, ValueError) as exc:
            handler._json(400, {"id": plugin_id, "error": str(exc)[:300]})
            return True
        status = snapshot()["plugins"].get(plugin_id, {}).get("status")
        queued = status == "waiting" and action != "stop"
        handler._json(200 if ok else 202 if queued else 404,
                      {"id": plugin_id, action: ok, "status": status})
        return True
    if path.startswith("/plugins/") and path.endswith("/ingest"):
        if not _plugin_authorized(handler):
            handler._json(401, {"error": "invalid plugin token"})
            return True
        plugin_id = path.split("/")[2]
        payload = _read_json(handler)
        if payload is None:
            return True
        if plugin_id == "browser" and "rule_id" in payload and not local_trigger_client(handler, browser=True):
            return True
        manifest = service.registry.get(plugin_id)
        if manifest and payload.get("type") not in (manifest.get("triggers") or []):
            handler._json(400, {"error": f"plugin does not declare trigger type {payload.get('type')!r}"})
            return True
        try:
            event, duplicate = service.ingest(plugin_id, payload)
        except (KeyError, ValueError, TriggerBackpressure) as exc:
            rule_error(handler, exc)
            return True
        handler._json(200 if duplicate else 201, {"event": public_event(event), "duplicate": duplicate})
        return True
    if path.startswith("/plugins/") and path.endswith("/settings"):
        plugin_id = path.split("/")[2]
        payload = _read_json(handler)
        if payload is None:
            return True
        trusted = payload.get("trusted")
        auto = payload.get("auto_execute")
        handler._json(200, {"plugin_id": plugin_id, "settings": service.store.set_plugin(
            plugin_id,
            None if trusted is None else bool(trusted),
            None if auto is None else bool(auto),
        )})
        return True
    if path.startswith("/triggers/events/") and path.endswith("/approve"):
        if _read_json(handler) is None:
            return True
        event = service.approve(path.split("/")[3])
        handler._json(200 if event else 404, {"event": public_event(event)} if event else {"error": "event not waiting"})
        return True
    return False
