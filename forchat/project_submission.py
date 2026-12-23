"""Turn a confirmed project requirement into one immutable run request."""
from __future__ import annotations

import re
from functools import partial

from .project_task_input import freeze_task_input, task_base_mode, task_card_fields
from .project_task_workflow import project_task_workflow
from .session_attachments import ATTACHMENT_ID
from .session_store import DOT_SESSION
from .session_work_plan import handoff_plan

_REQUEST_ID = re.compile(r"[a-z0-9][a-z0-9-]{7,47}\Z")


def _source(tasks, project_id: str, raw) -> tuple[dict, str | None]:
    if not isinstance(raw, dict) or set(raw) != {"sessionId", "messageId", "attachmentIds"}:
        raise ValueError("请明确选择来源消息和附件")
    session_id, message_id, ids = raw["sessionId"], raw["messageId"], raw["attachmentIds"]
    if (not isinstance(session_id, str) or not isinstance(message_id, str)
            or not isinstance(ids, list) or len(ids) > 40
            or any(not isinstance(item, str) or not ATTACHMENT_ID.fullmatch(item) for item in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("任务来源或附件选择无效")
    session = tasks.sessions.get(session_id, materialize_messages=False)
    if session is None or (session_id != DOT_SESSION and session["project_id"] != project_id):
        raise LookupError("所选会话不属于这个项目")
    return {"session_id": session_id, "message_id": message_id, "attachment_ids": ids}, session.get("workflow_id")


def submit_task(tasks, project_id: str, payload: dict, *, work=None) -> dict:
    fields = {"title", "requirements", "acceptance", "requestId", "baseRunId"}
    if not fields.issubset(payload) or set(payload) - fields - {"source", "requireLatestSource", "workflowId", "partId", "baseMode","freshWorkspace"}:
        raise ValueError("请先确认完整的任务卡")
    require_latest_source = payload.get("requireLatestSource", False)
    fresh = payload.get("freshWorkspace", False)
    if type(fresh) is not bool or fresh and payload.get("baseMode") != "working-directory":
        raise ValueError("清空测试仅适用于当前项目目录")
    if type(require_latest_source) is not bool or require_latest_source and "source" not in payload:
        raise ValueError("确认对话草稿需要来源消息")
    title, requirements, acceptance = task_card_fields(payload)
    request_id, base = payload["requestId"], payload["baseRunId"]
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        raise ValueError("无效的任务请求 ID")
    if base is not None and (not isinstance(base, str) or not base):
        raise ValueError("请选择有效的起始版本")
    goal = f"最终要求\n{requirements}\n\n验收条件\n{acceptance}"
    source, session_workflow = _source(tasks, project_id, payload["source"]) if "source" in payload else (None, None)
    workflow_id = payload.get("workflowId")
    part_id = payload.get("partId")
    if part_id is not None:
        if source is None:
            raise ValueError("请从项目会话确认本次运行范围")
        if "workflowId" not in payload:
            workflow_id = project_task_workflow(session_workflow)["id"]
    if work is None and ("workflowId" in payload or part_id is not None) and (
        not source or workflow_id != project_task_workflow(session_workflow)["id"]
    ):
        raise ValueError("会话的工作流已变更，请重新确认任务")
    prepare = None
    task_input = {"requirements": requirements, "acceptance": acceptance}
    if work:
        goal += handoff_plan(work.get("sessionPlan"))
        task_input["work_id"] = work["id"]
        for key in ("revisionOf", "parentWork"):
            if key in work:
                task_input[key] = work[key]
    if source:
        prepare = partial(freeze_task_input, tasks.sessions, source["session_id"], source["message_id"], goal,
                          attachment_ids=source["attachment_ids"], handoff_id=f"task-{request_id}",
                          require_latest_source=require_latest_source)
        task_input.update(source)
    base_mode = task_base_mode(payload)
    return tasks.submit(project_id, goal, title=title, prepare=prepare,
                        request_id=f"task:{request_id}", task_input=task_input,
                        base_run_id=base, expected_empty_base=base is None and not base_mode,
                        workflow_id=workflow_id, part_id=part_id, base_mode=base_mode, **({"fresh": True} if fresh else {}),
                        **({"expected_workflow": work["workflowSha256"]} if work else {}))
