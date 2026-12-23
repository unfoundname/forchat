"""Loopback-only management of saved personal and project memory."""
from __future__ import annotations

from urllib.parse import parse_qs, unquote, urlsplit

from .memory_payload import startup_references
from .memory_store import (
    MAX_RESULTS,
    MemoryConflict,
    MemoryStore,
    MemoryUnavailable,
    project_scope,
    search_entries,
)
from .run_memory import project_references
from .session_request import preference_request
from .trigger_rule_http import local_trigger_client


def _scopes(sessions) -> list[dict[str, str]]:
    choices = [{"scope": "personal", "name": "个人"}]
    for project in sessions.list_projects():
        try:
            scope = project_scope(project["id"])
        except ValueError:
            continue
        choices.append({"scope": scope, "name": project["name"]})
    return choices


def _scope(path: str, sessions) -> str:
    value = unquote(path, errors="strict")
    if value not in {entry["scope"] for entry in _scopes(sessions)}:
        raise LookupError("找不到这个记忆范围")
    return value


def _memory_route(handler, path: str, sessions, *, write: bool) -> bool:
    if path != "/memory" and not path.startswith("/memory/"):
        return False
    parts = path.split("/")
    try:
        # A bounded read avoids a Windows connection reset when the owner check rejects a POST.
        data = preference_request(handler, "无效的记忆请求", maximum=100_000) if write else {}
        if not local_trigger_client(handler, action="管理记忆"):
            return True
        store = MemoryStore(sessions.root)
        if write:
            if len(parts) == 2 and set(data) == {"enabled"}:
                handler._json(200, {"enabled": store.set_enabled(data["enabled"])})
            elif len(parts) == 3 and {"title", "text"} <= set(data) <= {
                    "title", "text", "id", "loading", "expectedUpdatedAt"}:
                if "id" in data and not isinstance(data["id"], str):
                    raise ValueError("无效的记忆编号")
                if "loading" in data and not isinstance(data["loading"], str):
                    raise ValueError("无效的加载方式")
                scope = _scope(parts[2], sessions)
                expected = data.pop("expectedUpdatedAt", None)
                handler._json(200 if "id" in data else 201, store.save(scope, **data, expected_updated_at=expected))
            elif len(parts) == 4 and parts[3] == "forget" and set(data) in ({"id"}, {"id", "expectedUpdatedAt"}):
                scope = _scope(parts[2], sessions)
                handler._json(200, {"forgotten": store.forget(scope, data["id"],
                                                              expected_updated_at=data.get("expectedUpdatedAt"))})
            else:
                raise ValueError("无效的记忆操作")
        elif len(parts) == 2:
            handler._json(200, {"enabled": store.enabled(), "scopes": _scopes(sessions)})
        elif len(parts) == 3:
            scope = _scope(parts[2], sessions)
            filters = parse_qs(urlsplit(handler.path).query)
            offset = int(filters.get("offset", ["0"])[0])
            limit = int(filters.get("limit", ["40"])[0])
            if not 0 <= offset <= 100_000 or not 1 <= limit <= MAX_RESULTS:
                raise ValueError("无效的记忆分页")
            notes = store.entries(scope)
            entries = search_entries(notes, filters.get("q", [""])[0])[offset:offset + limit + 1]
            eligible = notes if store.enabled() else []
            frozen = project_references(eligible) if scope != "personal" else eligible
            _, preview = startup_references(scope, frozen)
            preview["omitted"] = len(eligible) - len(frozen)
            handler._json(200, {"entries": entries[:limit], "hasMore": len(entries) > limit, "startup": preview})
        else:
            raise LookupError("无效的记忆地址")
    except LookupError as exc:
        handler._json(404, {"error": str(exc)})
    except MemoryConflict as exc:
        handler._json(409, {"error": str(exc)})
    except (MemoryUnavailable, OSError):
        handler._json(503, {"error": "暂时无法访问记忆"})
    except (TypeError, ValueError) as exc:
        handler._json(400, {"error": str(exc)[:240]})
    return True


def memory_get(handler, path: str, sessions) -> bool:
    return _memory_route(handler, path, sessions, write=False)


def memory_post(handler, path: str, sessions) -> bool:
    return _memory_route(handler, path, sessions, write=True)
