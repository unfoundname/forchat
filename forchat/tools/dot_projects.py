"""Workspace-level actions bound exclusively to the personal Dot conversation."""
from __future__ import annotations

import json
from contextvars import ContextVar

from ..dot_dispatch import DotDispatch, DotInputError
from ..registry import tool
from ..tool_bridge import bind_tool_context


_context: ContextVar[DotDispatch | None] = ContextVar("dot_project_dispatch", default=None)


@tool(
    description=(
        "在个人 Dot 中创建、选择项目，选择工作流，派工并查看项目的真实运行记录。用 inventory 核对已有项目和启用的工作流。"
        "create 以指定的本机目录创建一个项目并设为当前项目。bind 给已有项目关联来源目录；select 切换当前项目。"
        "create 和 bind 需要当前回合完全访问。尚未给工作目录时询问路径；涉及已有内容时核对来源。"
        "select_workflow 持久选择当前 Dot 工作流。history 查看项目历次运行，指定 run_id 查看详情。"
        "仅在用户明确要求时 pause 或 resume 指定运行。"
        "用户明确说开工后，才能用 maintain 给 maintenance_ready 项目提交任务。goal 写成可独立执行的最终要求，"
        "包含还生效的条款和验收，删掉已撤销的要求。attachment_ids 引用仍生效的原图或文本附件 ID。"
        "引用图片时必须提供其 ID，无附件传空数组。"
        "明确从冻结种子或独立运行目录启动一个或多个新项目时用 submit，分别填写名称和验收目标。"
        "每个项目的 attachment_ids 只列它要使用的已确认原图或文本附件。"
        "每次提交固定一份已启用的工作流，各项目有独立运行 ID。不要把已有仓库当成新建空项目。"
        "若工作流需要冻结输入，用已有批次的 batch_id 与 project_id 引用该项目的初始种子。"
        "用 status 核对异步状态，按工具返回的批次、项目和运行 ID 作答；已派发不等于已交付。"
    ),
    params={"action": "inventory/create/bind/select/select_workflow/maintain/submit/status/history/pause/resume。",
            "workflow_id": "已启用的工作流 ID。", "name": "create 的项目名称。",
            "source": "create/bind 的本地项目工作目录绝对路径。", "mode": "create 的 empty 或 existing。",
            "run_id": "history 查看某次运行；pause/resume 的指定运行 ID。",
            "projects": "submit 使用数组，每项含 name、goal，可选 attachment_ids 数组和含 batch_id、project_id 的 seed。",
            "batch_id": "status 查询的批次 ID。", "project_id": "已有项目 ID；维护和运行历史默认使用当前项目。",
            "goal": "maintain 的最终实施与验收要求。", "attachment_ids": "maintain 的有效附件 ID 数组。"},
)
def dot_projects(action: str, workflow_id: str | None = None,
                 projects: list[dict] | None = None, batch_id: str | None = None,
                 project_id: str | None = None, goal: str | None = None, attachment_ids: list[str] | None = None,
                 name: str | None = None, source: str | None = None, mode: str | None = None,
                 run_id: str | None = None) -> str:
    supplied = {key for key, value in locals().items() if key != "action" and value is not None}
    dispatch = _context.get()
    if dispatch is None:
        raise ValueError("此工具只在个人 Dot 会话可用。")
    try:
        if project_id is None and action in ("maintain", "history", "pause", "resume"):
            project_id = dispatch.selected_project()
        if action == "inventory" and not supplied:
            result = dispatch.inventory()
        elif action == "create" and supplied == {"name", "source", "mode"}:
            result = dispatch.create_project(name, source, mode)
        elif action == "bind" and supplied == {"project_id", "source"}:
            result = dispatch.bind_project(project_id, source)
        elif action == "select" and supplied == {"project_id"}:
            result = dispatch.select_project(project_id)
        elif action == "select_workflow" and supplied == {"workflow_id"}:
            result = dispatch.select_workflow(workflow_id)
        elif action == "maintain" and supplied <= {"project_id", "goal", "attachment_ids", "workflow_id"}:
            result = dispatch.maintain(project_id, goal, attachment_ids, workflow_id)
        elif action == "history" and supplied <= {"project_id", "run_id"}:
            result = dispatch.history(project_id, run_id)
        elif action in ("pause", "resume") and "run_id" in supplied and supplied <= {"project_id", "run_id"}:
            result = dispatch.control_run(action, project_id, run_id)
        elif action == "submit" and supplied == {"workflow_id", "projects"}:
            result = dispatch.submit(workflow_id, projects)
        elif action == "status" and supplied == {"batch_id"} and isinstance(batch_id, str):
            result = dispatch.status(batch_id)
        else:
            raise DotInputError("操作或参数不匹配。create 需 name/source/mode；维护需 goal/attachment_ids；控制运行需 run_id。")
    except DotInputError:
        raise
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        raise ValueError("无法完成该操作。请核对批次、冻结输入和工作流，重复提交须与原清单一致。") from exc
    return json.dumps(result, ensure_ascii=False)


def bind_dot_projects(dispatch: DotDispatch):
    return bind_tool_context(dot_projects.__name__, _context, dispatch)
