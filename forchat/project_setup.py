"""Register a project only after its local working directory is ready."""
from __future__ import annotations

from contextlib import contextmanager

from .session_request import session_browser_request


def create_project_with_source(tasks, payload: dict, *, create_directory=False, reuse_matching=False) -> dict:
    if set(payload) != {"name", "source", "mode"}:
        raise ValueError("请填写项目名称、起始内容和工作目录")
    name, source, mode = payload["name"], payload["source"], payload["mode"]
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 50:
        raise ValueError("项目名称须为 1 至 50 个字符")
    if mode not in ("empty", "existing"):
        raise ValueError("请选择从空目录开始或使用已有内容")
    local = tasks.source_path(source, allow_new=create_directory and mode == "empty")
    if mode == "empty" and local.exists() and next(local.iterdir(), None) is not None:
        raise ValueError("从零开始时请选择空目录。要使用其中的文件，请选择使用已有内容。")
    if reuse_matching:
        for row in tasks.sessions.list_projects():
            if row["name"].casefold() == name.strip().casefold():
                binding = tasks.binding(row["id"])
                if not row.get("archived") and binding and binding["source"] == str(local):
                    return row
                raise ValueError("项目名称已存在，请选择已有项目，或使用另一个项目名称。")

    @contextmanager
    def setup(project_id):
        directory = tasks._directory(project_id)
        with tasks._transaction(directory):
            if tasks._state(directory) is not None or any(item["id"] == project_id for item in tasks.sessions.list_projects()):
                raise ValueError("项目状态已存在，请重新提交")
            tasks._bind_source(directory, local)
            try:
                yield
            except (ValueError, OSError, RuntimeError):
                (directory / "binding.json").unlink(missing_ok=True)
                raise

    made_directory = create_directory and mode == "empty" and not local.exists()
    if made_directory:
        local.mkdir()
    try:
        return tasks.sessions.create_project(name, setup=setup)
    except (ValueError, OSError, RuntimeError):
        if made_directory:
            # Leave any files another process has written in the meantime.
            try:
                local.rmdir()
            except OSError:
                pass
        raise


def configured_project_post(handler, manager, payload: dict) -> bool:
    if not isinstance(payload, dict) or not ("source" in payload or "mode" in payload):
        return False
    if not session_browser_request(handler):
        handler._json(403, {"error": "跨站请求不能新建项目"})
        return True
    tasks = getattr(manager, "project_tasks", None)
    if tasks is None:
        handler._json(503, {"error": "项目服务暂不可用"})
        return True
    try:
        project = create_project_with_source(tasks, payload)
    except ValueError as exc:
        handler._json(400, {"error": str(exc)})
    except (OSError, RuntimeError):
        handler._json(503, {"error": "无法读取工作目录或保存项目"})
    else:
        handler._json(201, project)
    return True
