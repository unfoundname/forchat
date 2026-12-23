"""HTTP/SSE 服务：把 runtime 以事件流方式暴露成后端接口。

默认只绑定 `127.0.0.1`。可用 FORCHAT_SERVER_TOKEN 开启 Bearer 鉴权。

接口：
    GET  /health                 → {"ok": true}
    GET  /runs                   → 运行列表（同 --runs 的数据）
    POST /runs                   → {"workflow": "minimal", "goal": "..."} → {"id": "...", "run_dir": "..."}
    GET  /runs/<id>              → 状态、worker 数、tokens、最后一份报告
    GET  /ui/                     → ForChat 桌面工作台
GET  /runs/<id>/live        → 活跃 run 的实时 worker/上下文/当前工具/当前输出
GET  /runs/<id>/events       → SSE：从第 0 条开始推送事件，运行结束发送 [DONE]
    GET  /runs/<id>/plans        → 每个 worker 当前 plan
    GET  /runs/<id>/plans/<wid>  → 单个 worker plan + revision 历史
"""
from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Callable
from urllib.parse import parse_qs, urlparse

from .app_paths import app_data_dir
from .audio_transcription import transcription_post
from .automation_dispatch import start_automation
from .diagnostics_http import diagnostics_get, media_post
from .http_metrics import serve_metrics
from .plugin_workspace import PluginWorkspace
from .project_preview import ProjectPreviews
from .project_tasks import ProjectTasks
from .project_workspace import ProjectWorkspace
from .run_download import download_headers, run_download
from .run_events import stream_run_events
from .run_history import worker_history_response
from .run_http import start_options, steer_run, worker_action
from .run_insights import RunInsights
from .run_services import default_manager as _default_manager
from .secrets_http import try_secrets_post
from .server_manager import RunManager
from .session_http import (
    inventory_get,
    inventory_post,
    session_access_post,
    session_browser_request,
    session_get,
    session_message_post,
    session_worker_form_post,
    session_workflow_id,
    session_workflow_patch,
)
from .session_request import reject_mutation_request
from .session_store import SessionStore
from .session_stream import stream_reply
from .settings_http import settings_get, settings_post
from .settings_store import SettingsStore
from .trigger_http import trigger_get, trigger_post
from .trigger_service import TriggerService
from .trigger_store import TriggerStore
from .trigger_store import default_path as trigger_path
from .ui_assets import serve_ui


def _make_handler(manager: RunManager) -> type[BaseHTTPRequestHandler]:
    profile = manager.runs_root.resolve().parent
    sessions = SessionStore(profile / ".sessions")
    manager.project_tasks = ProjectTasks(manager, sessions)
    manager.project_workspace = ProjectWorkspace(manager.project_tasks)
    manager.project_previews = ProjectPreviews(sessions, manager.project_tasks)
    insights = manager.run_insights = RunInsights(manager, sessions)
    insights.warm()
    settings_store = manager.settings_store = SettingsStore(None if profile == app_data_dir() else profile / "settings.json")
    def workflow_exists(workflow):
        try:
            return session_workflow_id(workflow, manager) is not None
        except ValueError:
            return False

    def start_rule(workflow, goal, payload, event_id):
        if workflow and not workflow_exists(workflow):
            raise ValueError("所选工作流已停用或移除")
        return start_automation(manager, sessions, settings_store, workflow, goal, payload, event_id)

    trigger_service = TriggerService(TriggerStore(trigger_path(profile)), manager.start, workflow_exists=workflow_exists,
                                     start_rule=start_rule, run_statuses=insights.statuses)
    plugin_workspace = PluginWorkspace(trigger_service.registry, sessions, manager.project_tasks)
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        @staticmethod
        def stop_triggers():
            manager.project_workspace.close()
            if service := getattr(manager.project_tasks, "deployment", None):
                service.close()
            plugin_workspace.runner.close()
            manager.project_previews.close()
            trigger_service.shutdown(wait=True)
            trigger_service.store.close()
        def log_message(self, fmt, *args):        # 安静一点，别刷屏
            return
        def _json(self, code: int, payload: dict | list) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, no-store")
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            try:
                self.wfile.write(body)
            except ConnectionError:
                self.close_connection = True
        def _authorized(self) -> bool:
            if not manager.token:
                return True
            expected = f"Bearer {manager.token}"
            return self.headers.get("Authorization", "") == expected
        def _deny(self) -> bool:
            """鉴权 + 限流；被拒时已经写好响应，返回 True。"""
            if not self._authorized():
                self.close_connection = True
                self._json(401, {"error": "unauthorized"})
                return True
            path = urlparse(self.path).path
            # Loading static chunks or following the graph must not lock out
            # a user's pause/stop request on the same desktop.
            family = ("control" if self.command != "GET" else
                      "ui" if path == "/ui" or path.startswith("/ui/") else
                      "observe" if path == "/workspace" or path.endswith("/graph") else "read")
            if not manager.allow(f"{family}:{self.client_address[0]}"):
                self.close_connection = True
                self._json(429, {"error": "rate limited"})
                return True
            return False

        def do_GET(self) -> None:                  # noqa: N802
            if self._deny():
                return
            request = urlparse(self.path)
            if serve_ui(self, request.path):
                return
            path = request.path.rstrip("/") or "/"
            if plugin_workspace.get(self, path) or trigger_get(self, path, trigger_service):
                return
            if path == "/health":
                self._json(200, {"ok": True})
                return
            if path == "/settings":
                settings_get(self, settings_store)
                return
            if path == "/metrics":
                serve_metrics(self, manager, trigger_service)
                return
            if path == "/insights":
                self._json(200, insights.snapshot())
                return
            if diagnostics_get(self, path, manager):
                return
            if inventory_get(self, sessions, path, manager):
                return
            if session_get(self, sessions, path, manager.project_tasks):
                return
            if path == "/runs" and urlparse(self.path).query:
                query = dict(part.split("=", 1) for part in urlparse(self.path).query.split("&") if "=" in part)
                session_id = query.get("session_id")
                if session_id:
                    item = sessions.get(session_id)
                    if not item:
                        self._json(404, {"error": "session not found"})
                        return
                    selected = set(item.get("run_ids", []))
                    self._json(200, {"runs": [run for run in manager.list_runs() if run.get("id") in selected]})
                    return
            if path == "/runs":
                runs = manager.list_runs()
                sessions.sync_runs(runs)
                self._json(200, {"runs": runs})
                return
            if path.startswith("/runs/"):
                parts = path.split("/")
                if len(parts) == 3:
                    item = manager.status(parts[2])
                    self._json(200 if item else 404, item or {"error": "not found"})
                    return
                if len(parts) == 4 and parts[3] == "live":
                    item = manager.live(parts[2])
                    self._json(200 if item else 404, item or {"error": "run not active"})
                    return
                if len(parts) == 4 and parts[3] == "events":
                    self._stream_events(parts[2])
                    return
                if len(parts) == 4 and parts[3] == "graph":
                    params = parse_qs(urlparse(self.path).query)
                    item = (manager.graph(parts[2], timeline=True, revision=params.get("revision", [None])[0])
                            if params.get("timeline") == ["1"] else manager.graph(parts[2]))
                    self._json(200 if item else 404, item or {"error": "not found"})
                    return
                if len(parts) == 4 and parts[3] == "plans":
                    items = manager.plans(parts[2])
                    self._json(200 if items is not None else 404,
                               {"plans": items} if items is not None
                               else {"error": "not found"})
                    return
                if len(parts) == 5 and parts[3] == "plans":
                    item = manager.plan(parts[2], parts[4])
                    self._json(200 if item else 404,
                               item or {"error": "not found"})
                    return
                if len(parts) in (4, 5) and parts[3] == "reports":
                    identity = None if len(parts) == 4 else parts[4].removesuffix(".md")
                    result = manager.reports(parts[2], identity) if identity is None or parts[4].endswith(".md") else None
                    if result is None:
                        self._json(404, {"error": "report not found"})
                    elif identity is None:
                        self._json(200, result)
                    else:
                        data = result.encode("utf-8", errors="replace")
                        download_headers(self, parts[4], len(data), "text/markdown; charset=utf-8", private=True)
                        self.wfile.write(data)
                    return
                if len(parts) == 6 and parts[3] == "workers" and parts[5] == "history":
                    worker_history_response(self, manager.runs_root, parts[2], parts[4])
                    return
                if len(parts) == 4 and parts[3] == "artifacts":
                    items = manager.artifacts(parts[2])
                    self._json(200 if items is not None else 404,
                               {"artifacts": items} if items is not None
                               else {"error": "not found"})
                    return
                if len(parts) >= 5 and parts[3] in ("artifacts", "delivery-files"):
                    run_download(self, manager, parts)
                    return
            self._json(404, {"error": "not found"})
        def do_PATCH(self) -> None:                # noqa: N802
            if self._deny():
                return
            parts = urlparse(self.path).path.rstrip("/").split("/")
            if len(parts) != 3 or parts[1] != "sessions" or not parts[2]:
                reject_mutation_request(self, 404, "not found")
                return
            if not session_browser_request(self):
                reject_mutation_request(self, 403, "跨站请求不能修改会话")
                return
            session_workflow_patch(self, sessions, parts[2], manager)

        def do_POST(self) -> None:                 # noqa: N802
            if self._deny():
                return
            path = urlparse(self.path).path.rstrip("/")
            if media_post(self,path,manager):
                return
            if path == "/audio/transcriptions":
                try:
                    transcription_post(self, settings_store)
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                    # Dictation may have been cancelled or its composer unmounted.
                    self.close_connection = True
                return
            if try_secrets_post(self, path, manager.secret_broker):
                return
            if plugin_workspace.post(self, path) or trigger_post(self, path, trigger_service):
                return
            if path.startswith("/runs/") and "/workers/" in path:
                parts = path.strip("/").split("/")
                # /runs/<id>/workers/<wid>/stop|replace
                if len(parts) == 5 and parts[2] == "workers" and parts[4] in ("stop", "replace"):
                    run_id, worker_id, action = parts[1], parts[3], parts[4]
                    worker_action(self, manager, run_id, worker_id, action)
                    return
            if path.startswith("/runs/") and path.endswith("/stop"):
                run_id = path.split("/")[2]
                try:
                    stopped = manager.stop(run_id)
                except OSError:
                    self._json(503, {"error": "暂时无法完成运行取消请求"})
                    return
                if stopped is None:
                    self._json(404, {"error": "run not found"})
                else:
                    self._json(200, {"id": run_id, "stopped_workers": stopped})
                return
            if path == "/settings":
                if not session_browser_request(self):
                    self.close_connection = True
                    self._json(403, {"error": "跨站请求不能修改设置"})
                    return
                settings_post(self, settings_store)
                return
            if (path == "/sessions" or path.startswith("/sessions/")) and not session_browser_request(self):
                reject_mutation_request(self, 403, "跨站请求不能修改会话")
                return
            if inventory_post(self, sessions, path, manager, default_access_mode=settings_store.default_access_mode):
                return
            if path == "/sessions":
                length = int(self.headers.get("Content-Length", "0"))
                try:
                    payload = json.loads(self.rfile.read(length) or b"{}")
                except json.JSONDecodeError:
                    self._json(400, {"error": "invalid json"})
                    return
                try:
                    if not isinstance(payload, dict):
                        raise ValueError("无效的会话请求")
                    item = sessions.create(
                        str(payload.get("title") or "未命名会话"),
                        str(payload.get("project_id") or "default"),
                        str(payload.get("project_name") or "默认项目"),
                        access_mode=payload.get("access_mode", settings_store.default_access_mode),
                        workflow_id=session_workflow_id(payload.get("workflow_id"), manager),
                    )
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})
                    return
                self._json(201, item)
                return
            if path.startswith("/sessions/"):
                parts = path.split("/")
                if len(parts) == 5 and parts[3] == "worker-forms":
                    session_worker_form_post(self, sessions, parts[2], parts[4])
                    return
                if len(parts) == 4 and parts[3] == "access":
                    session_access_post(self, sessions, parts[2])
                    return
                if len(parts) == 4 and parts[3] in ("messages", "draft"):
                    session_message_post(self, sessions, parts[2], draft=parts[3] == "draft",
                                         work=manager.project_tasks.work)
                    return
                if len(parts) == 4 and parts[3] == "reply-stream":
                    stream_reply(self, sessions, manager, parts[2], automations=trigger_service, settings=settings_store)
                    return
                if len(parts) == 4 and parts[3] == "briefs":
                    length = int(self.headers.get("Content-Length", "0"))
                    try:
                        payload = json.loads(self.rfile.read(length) or b"{}")
                    except json.JSONDecodeError:
                        self._json(400, {"error": "invalid json"})
                        return
                    brief = sessions.add_brief(parts[2], str(payload.get("title") or ""), str(payload.get("body") or ""))
                    self._json(201 if brief else 404, brief or {"error": "session not found"})
                    return
                if len(parts) == 4 and parts[3] == "start":
                    length = int(self.headers.get("Content-Length", "0"))
                    try:
                        payload = json.loads(self.rfile.read(length) or b"{}")
                        if not isinstance(payload, dict):
                            raise ValueError("无效的运行请求")
                    except ValueError as exc:
                        self._json(400, {"error": str(exc)[:240]})
                        return
                    session = sessions.get(parts[2])
                    if session is None:
                        self._json(404, {"error": "session not found"})
                        return
                    try:
                        workflow = str(payload.get("workflow") or
                                       session_workflow_id(session.get("workflow_id"), manager) or "minimal")
                    except ValueError as exc:
                        self._json(400, {"error": str(exc)})
                        return
                    title = str(payload.get("brief_title") or session.get("title") or "执行 brief")
                    body = str(payload.get("brief_body") or "")
                    goal = str(payload.get("goal") or body or session.get("title") or "").strip()
                    if not goal:
                        self._json(400, {"error": "goal 不能为空"})
                        return
                    brief = sessions.add_brief(parts[2], title, body)
                    try:
                        options = start_options(payload)
                        started = manager.start(workflow, goal, **options)
                    except ValueError as exc:
                        self._json(400, {"error": str(exc)})
                        return
                    sessions.attach_run(parts[2], started["id"])
                    self._json(202, {**started, "brief": brief, "session_id": parts[2]})
                    return
                if len(parts) == 4 and parts[3] == "runs":
                    length = int(self.headers.get("Content-Length", "0"))
                    try:
                        payload = json.loads(self.rfile.read(length) or b"{}")
                    except json.JSONDecodeError:
                        self._json(400, {"error": "invalid json"})
                        return
                    item = sessions.attach_run(parts[2], str(payload.get("run_id") or ""))
                    self._json(200 if item else 404, item or {"error": "session not found"})
                    return
            if path.startswith("/runs/") and path.endswith("/message"):
                steer_run(self, manager, sessions, path.split("/")[2])
                return
            if path != "/runs":
                self._json(404, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                self._json(400, {"error": "invalid json"})
                return
            workflow = str(payload.get("workflow", "minimal"))
            goal = str(payload.get("goal", "")).strip()
            if not goal:
                self._json(400, {"error": "goal 不能为空"})
                return
            try:
                options = start_options(payload)
                started = manager.start(workflow, goal, **options)
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
                return
            session_id = str(payload.get("session_id") or "")
            if session_id:
                sessions.attach_run(session_id, started["id"])
            self._json(202, {**started, "session_id": session_id or None})

        def _stream_events(self, run_id: str) -> None:
            stream_run_events(
                self, manager._run_directory(run_id),
                executor_status=manager._executor_status,
            )

    manager.project_tasks.work.resume_pending()
    return Handler


def _watch_desktop(server, manager, host):
    """A private control pipe can end normally or reach EOF on a desktop crash."""
    import psutil

    try:
        owner = psutil.Process(host)
        if owner.create_time() <= psutil.Process().create_time():
            if os.environ.get("FORCHAT_DESKTOP_CONTROL") == "stdin" and sys.stdin is not None:
                try:
                    for line in sys.stdin:
                        if line.strip() == "shutdown":
                            break
                except (OSError, ValueError):
                    pass
            else:
                owner.wait()
    except psutil.NoSuchProcess:
        pass
    except psutil.AccessDenied:
        # A denied query is not evidence the desktop exited.
        return
    with manager._lock:
        running = tuple(manager._running)
    try:
        for run_id in running:
            manager.stop(run_id)
    finally:
        server.shutdown()


def serve(
    host: str = "127.0.0.1",
    port: int = 8000,
    manager_factory: Callable[[], RunManager] | None = None,
) -> None:
    manager = manager_factory() if manager_factory else _default_manager()
    if not manager.token and host not in ("127.0.0.1", "localhost"):
        raise SystemExit("绑定非本机地址时必须设置 FORCHAT_SERVER_TOKEN")
    server = ThreadingHTTPServer((host, port), BaseHTTPRequestHandler)
    auth = "Bearer token" if manager.token else "无鉴权（仅建议本机）"
    try:
        handler = _make_handler(manager)
        server.RequestHandlerClass = handler
        host_pid = os.environ.get("FORCHAT_DESKTOP_HOST_PID")
        if host_pid and host_pid == str(os.getppid()) and os.environ.get("FORCHAT_WORKSPACE_TOKEN"):
            Thread(target=_watch_desktop, args=(server, manager, int(host_pid)),
                   name="desktop-lifetime", daemon=True).start()
        from .recovery import recover_frontend_checks
        Thread(target=recover_frontend_checks, args=(manager,), name="recover-project-checks", daemon=True).start()
        print(f"[serve] http://{host}:{port}  auth={auth}")
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        from .plugin_runtime import close as close_plugins
        try:
            if hasattr(server.RequestHandlerClass, "stop_triggers"):
                server.RequestHandlerClass.stop_triggers()
        finally:
            close_plugins()
