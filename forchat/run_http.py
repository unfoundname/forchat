"""Per-run isolation options accepted by HTTP start endpoints."""
from __future__ import annotations

import json
import os
import re
from hashlib import sha256
from typing import Any

from .primitives import IsolationPolicy
from .project_retry import read_attempt
from .session_request import reject_mutation_request, session_browser_request
from .session_store import SessionStore


def _control(handler, fields):
    maximum = 64000
    if not session_browser_request(handler):
        reject_mutation_request(handler, 403, "请在本机工作台操作当前运行", maximum=maximum)
        return None
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if not 0 <= length <= maximum:
            handler.close_connection = True
            raise ValueError
        payload = json.loads(handler.rfile.read(length) or b"{}")
        if not isinstance(payload, dict) or set(payload) - fields:
            raise ValueError
        number = payload.get("delivery")
        if "delivery" in payload and (type(number) is not int or number < 1):
            raise ValueError
        return payload
    except ValueError:
        handler._json(400, {"error": "无效的运行指令或交付轮次"})
        return None


def worker_action(handler, manager, rid, wid, action):
    data = _control(handler, {"delivery","task"} if action == "replace" else {"delivery"})
    if data is None:
        return
    if action == "stop":
        result = manager.stop_worker(rid, wid, expected_delivery=data.get("delivery"))
    else:
        task = data.get("task")
        if task is not None and (not isinstance(task, str) or not task.strip()):
            handler._json(400, {"error":"无效的替换任务"})
            return
        result = manager.replace_worker(rid, wid, task, expected_delivery=data.get("delivery"))
    if result is None:
        handler._json(404, {"error": "run not live"})
    elif not result:
        handler._json(409, {"error": "实例已结束、交付轮次变化或当前无法接替。请核对运行记录。"})
    elif action == "stop":
        handler._json(200, {"id":rid,"worker_id":wid,"stopped":True})
    else:
        handler._json(200, {"old":wid,"new":result})


def steer_run(handler: Any, manager: Any, sessions: SessionStore, run_id: str) -> None:
    payload = _control(handler, {"text", "worker_id", "delivery", "requestId"})
    if payload is None:
        return
    text, target = payload.get("text"), payload.get("worker_id")
    key, number = payload.get("requestId"), payload.get("delivery")
    if (not isinstance(text, str) or not text.strip() or (target is not None and (
            not isinstance(target, str) or not target or number is None))
            or (key is not None and (not isinstance(key,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{8,96}", key)))):
        handler._json(400, {"error": "请填写指令并核对目标和交付轮次"})
        return
    text = text.strip()
    worker_id = manager.steer(run_id, text, worker_id=target, expected_delivery=number, request_id=key)
    if worker_id is None:
        handler._json(404, {"error": "run is not live"})
        return
    if not worker_id:
        handler._json(409, {"error": "指定的实例或交付轮次已结束，或请求已用于另一条指令"})
        return
    session = sessions.session_for_run(run_id)
    if session:
        pid = session["project_id"]
        attempt = read_attempt(manager.project_tasks._directory(pid), pid, run_id)
        source = (attempt.get("task_input") or {}).get("session_id")
        actual = sessions.get(source, materialize_messages=False) if source else None
        sid = source if actual and actual["project_id"] == pid else session["id"]
        ident = sha256((run_id+"\0"+key).encode()).hexdigest() if key else None
        try:
            sessions.add_message(sid, "user", text, request_id=ident)
        except (OSError,ValueError):
            handler._json(503, {"error":"指令已排入执行队列，但会话记录尚未保存。请用相同请求核对。"})
            return
    handler._json(202, {"run_id": run_id, "worker_id": worker_id, "queued": True})


def start_options(payload: dict[str, Any]) -> dict[str, Any]:
    options: dict[str, Any] = {}
    if "part_id" in payload:
        part_id = payload["part_id"]
        if not isinstance(part_id, str) or not part_id:
            raise ValueError("part_id must be a declared workflow part")
        options["part_id"] = part_id
    if os.environ.get("FORCHAT_DEFAULT_NETWORK") == "none":
        options["isolation"] = IsolationPolicy(network="none")
    if os.environ.get("FORCHAT_WORKTREES") == "1":
        options["worktrees"] = True
    for key, env_key in {
        "memory_mb": "FORCHAT_MEMORY_MB",
        "run_memory_mb": "FORCHAT_RUN_MEMORY_MB",
        "run_cpu_seconds": "FORCHAT_RUN_CPU_SECONDS",
        "run_disk_mb": "FORCHAT_RUN_DISK_MB",
    }.items():
        raw_limit = os.environ.get(env_key)
        if raw_limit and int(raw_limit) > 0:
            options[key] = int(raw_limit)
    raw = payload.get("isolation")
    if raw is not None:
        if not isinstance(raw, dict):
            raise ValueError("isolation must be an object")
        options["isolation"] = IsolationPolicy.from_dict(raw)
    worktrees = payload.get("worktrees")
    if worktrees is not None:
        if not isinstance(worktrees, bool):
            raise ValueError("worktrees must be boolean")
        options["worktrees"] = worktrees
    handles = payload.get("secret_handles")
    if handles is not None:
        if not isinstance(handles, dict) or any(
            not isinstance(k, str) or not isinstance(v, str) for k, v in handles.items()
        ):
            raise ValueError("secret_handles must be an object of strings")
        options["secret_handles"] = dict(handles)
    memory = payload.get("memory_mb")
    if memory is not None:
        if isinstance(memory, bool) or not isinstance(memory, int) or memory <= 0:
            raise ValueError("memory_mb must be a positive integer")
        options["memory_mb"] = memory
    run_memory = payload.get("run_memory_mb")
    if run_memory is not None:
        if isinstance(run_memory, bool) or not isinstance(run_memory, int) or run_memory <= 0:
            raise ValueError("run_memory_mb must be a positive integer")
        options["run_memory_mb"] = run_memory
    run_cpu = payload.get("run_cpu_seconds")
    if run_cpu is not None:
        if isinstance(run_cpu, bool) or not isinstance(run_cpu, int) or run_cpu <= 0:
            raise ValueError("run_cpu_seconds must be a positive integer")
        options["run_cpu_seconds"] = run_cpu
    run_disk = payload.get("run_disk_mb")
    if run_disk is not None:
        if isinstance(run_disk, bool) or not isinstance(run_disk, int) or run_disk <= 0:
            raise ValueError("run_disk_mb must be a positive integer")
        options["run_disk_mb"] = run_disk
    return options
