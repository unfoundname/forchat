"""Owner operations and credential-scoped ingress for saved automation rules."""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from .session_request import reject_mutation_request
from .trigger_rules import RuleConflict, compact_context, rule_preview
from .trigger_service import TriggerBackpressure


def public_event(event):
    """The activity feed contains references and compact metadata, never inline binary evidence."""
    data = compact_context({k: v for k, v in event.items() if k != "binding"})
    if event.get("binding"):
        rule = event["binding"]
        data.update(rule_id=rule["id"], rule_name=rule["name"], action=rule["action"])
    return data


def recent_activity(service, limit):
    events = [public_event(e) for e in service.store.events(limit)]
    run_ids = {event["run_id"] for event in events if event["run_id"]}
    statuses = service.run_statuses(run_ids) if run_ids and service.run_statuses else {}
    for event in events:
        if event["run_id"] in statuses:
            event["run_status"] = statuses[event["run_id"]]
    return events


def local_request(handler, *, browser=False):
    # A webpage with access to the loopback port may submit a form or rebind its DNS.
    # Only same-origin desktop / local CLI clients can manage rules or read channel credentials.
    host = handler.headers.get("Host", "")
    origin = handler.headers.get("Origin")
    try:
        peer = ipaddress.ip_address(handler.client_address[0]).is_loopback
        hostname = urlsplit("//" + host).hostname or ""
        local = hostname.lower() == "localhost" or ipaddress.ip_address(hostname).is_loopback
        sender = urlsplit(origin or "")
        extension = bool(browser and sender.scheme in ("chrome-extension", "moz-extension") and sender.hostname)
        same_origin = not origin or (sender.scheme in ("http", "https") and sender.netloc == host)
    except ValueError:
        peer = local = same_origin = extension = False
    return peer and local and (extension or (same_origin and handler.headers.get("Sec-Fetch-Site") != "cross-site"))


def local_trigger_client(handler, *, browser=False, action="管理自动化规则", rejected_body_limit: int | None = None):
    if local_request(handler, browser=browser):
        return True
    error = f"请在本机 ForChat 中{action}"
    if rejected_body_limit is None:
        handler._json(403, {"error": error})
    else:
        reject_mutation_request(handler, 403, error, maximum=rejected_body_limit)
    return False


def rule_get(handler, path, service, plugin_authorized):
    if path == "/triggers/browser-rules":
        if not plugin_authorized(handler):
            handler._json(401, {"error": "invalid plugin token"})
            return True
        if not local_trigger_client(handler, browser=True):
            return True
        rules = [{k: rule[k] for k in ("id", "name", "action")} for rule in service.store.rules()
                 if rule["enabled"] and rule["source"] == "browser"]
        handler._json(200, {"rules": rules})
        return True
    if path != "/triggers/rules":
        return False
    if local_trigger_client(handler):
        handler._json(200, {"rules": service.store.rules()})
    return True


def rule_post(handler, path, service, read_json):
    parts = path.strip("/").split("/")
    if parts[:2] not in (["triggers", "rules"], ["triggers", "hooks"]):
        return False
    hook = parts[1] == "hooks"
    payload = read_json(handler)
    if payload is None:
        return True
    if not hook and not local_trigger_client(handler):
        return True
    try:
        if hook and len(parts) == 3:
            rule_id = parts[2]
            event, duplicate = service.ingest("hook:" + rule_id, {"type": "message", **payload},
                                              hook_id=rule_id, hook_key=handler.headers.get("X-ForChat-Hook-Key", ""))
            handler._json(200 if duplicate else 201, {"event": public_event(event), "duplicate": duplicate})
        elif not hook and len(parts) in (2, 3):
            rule = service.save_rule(payload, parts[2] if len(parts) == 3 else None)
            handler._json(200 if len(parts) == 3 else 201, {"rule": rule})
        elif not hook and len(parts) == 4 and parts[3] == "preview":
            handler._json(200, rule_preview(service.store.rule(parts[2]), payload))
        elif not hook and len(parts) == 4 and parts[3] == "key":
            handler._json(200, {"key": service.store.hook_key(parts[2])})
        else:
            handler._json(404, {"error": "未找到自动化接口"})
    except (PermissionError, KeyError, ValueError, TriggerBackpressure) as exc:
        rule_error(handler, exc)
    return True


def rule_error(handler, exc):
    if isinstance(exc, TriggerBackpressure):
        handler._json(429, {"error": str(exc), "retry_after_ms": 250})
        return
    code = 403 if isinstance(exc, PermissionError) else 404 if isinstance(exc, KeyError) else 409 if isinstance(exc, RuleConflict) else 400
    handler._json(code, {"error": str(exc)[:240]})
