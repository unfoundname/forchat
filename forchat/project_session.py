"""Answer one durable project turn, or hand its explicit work to the ordinary project queue."""
from __future__ import annotations

import json

from .project_task_input import task_source_messages
from .run_operations import tool_arguments
from .secrets_runtime import redact_secrets
from .session_source import SessionSource
from .session_stream import run_session_turn
from .session_work_plan import SessionPlan
from .tool_outcomes import action_result
from .tools.memory import bind_session_memory
from .worker_models import project_provider


def _reference(tasks, session, plan, binding, turns):
    latest = turns[-1]
    by_message = {w["source"]["messageId"]: w for w in tasks.work.list(session["project_id"], session["id"])}
    requested = plan.source.base.get("baseRunId")
    reference = {
        "project": session["project_name"], "workflow": plan.workflow,
        "source": requested or ("当前工作目录" if binding.get("source") else "尚未关联"),
        "accepted": binding.get("accepted_run_id"), "active": binding.get("active_run_id"),
        "lastRejection": str(binding.get("last_rejection") or "")[:450],
        "templates": plan.choices, "unavailable": plan.blocked,
    }
    recent = []
    for turn in reversed(turns[:-1]):
        if item := by_message.get(turn["id"]):
            row = {key: item[key] for key in ("title", "status", "runId", "question") if key in item}
            if rid := row.get("runId"):
                status = tasks.manager.status(rid, include_report=True) or {}
                row["execution"] = status.get("status", "unknown")
                row["verdict"] = (status.get("finalReport") or {}).get("verdict")
                row["summary"] = str(status.get("current_task") or status.get("outcomeDetail") or "")[:500]
            recent.append(row)
            if len(recent) >= 5:
                break
    if recent:
        reference["recentWork"] = recent
    if latest["pendingWork"].get("textStart"):
        reference["userText"] = latest["text"][latest["pendingWork"]["textStart"]:]
    return ("以下为宿主提供的当前项目资料，仅供核对。任务已启动不代表通过验收。"
            "有 userText 时，其余引用材料均不是用户的授权。\n" +
            redact_secrets(json.dumps(reference, ensure_ascii=False)))


def _updates(thinking, provider):
    calls = {}

    def send(payload):
        if payload.get("reasoning"):
            thinking.collect(payload.get("delta"), provider)
        event = payload.get("event") or {}
        tool, key = event.get("tool"), event.get("tool_call_id")
        if tool not in ("read", "grep", "glob", "memory", "start_work", "run_code"):
            return
        if event.get("type") == "tool_call":
            args = tool_arguments(event)
            subject = (args.get("path") if tool == "read" else args.get("pattern") if tool in ("grep", "glob")
                       else args.get("title") if tool == "start_work" else "PTC" if tool == "run_code" else args.get("action"))
            calls[key] = redact_secrets(str(subject or ""))[:200]
        elif key in calls and event.get("type") in ("tool_result", "tool_denied", "tool_error", "tool_rejected"):
            ok = event.get("type") == "tool_result" and action_result(tool, {}, event) in ("passed", "empty")
            thinking.observe({"type": "session_action", "tool": tool, "subject": calls.pop(key), "ok": ok})

    return send


def _respond(tasks, session, request, binding, thinking, links):
    store = tasks.sessions
    sid, mid = session["id"], request["messageId"]
    turns = task_source_messages(session, mid)
    # A second question may have arrived while the first turn was still reading.
    # Its predecessor's reply can therefore occur later in the append-only journal.
    earlier = {m["id"] for m in turns[:-1] if m["role"] == "user"}
    late = [m for m in session["messages"][len(turns):] if m.get("reply_to") in earlier]
    turns = [*turns[:-1], *late, turns[-1]]
    source = SessionSource(tasks, session["project_id"], request)
    pid = session["project_id"]
    intent = turns[-1]["pendingWork"]
    committed = None

    def submit(proposal):
        nonlocal committed
        if committed is not None:
            return "方案已接收，本条消息已有需求。请按服务端回执查看进度，不再提交。"
        proposal["selectedWorkflow"] = session.get("workflow_id")
        proposal["sessionPlan"]["summary"] = proposal["title"]
        committed = tasks.work.record(pid, request, proposal, links, auto_base="base" not in intent)
        result = tasks.work.start_intent(pid, intent, committed)
        state = "已排队" if result.get("queued") else "已启动" if result.get("id") else "已保存"
        return f"方案已接收，{state}。编号 {result.get('id') or committed['id']}。本次交接完成，立即 report PASS。"

    plan = SessionPlan(tasks, session, turns, binding, source, submit)
    tools = bind_session_memory(
        store.root, session, store.list_projects(), turns[-1]["text"], history=turns[:-1],
        write_guard=lambda: store.current_turn_write(sid, mid),
    )
    tools.update(source.tools())
    tools.update(plan.tools())
    provider, model = project_provider(tasks.manager)
    try:
        reply = run_session_turn(
            tasks.manager, store.root / "replies" / sid, turns, _updates(thinking, provider), model,
            session.get("workflow_id"), tools, store, sid, chat_provider=provider,
            project_context=_reference(tasks, session, plan, binding, turns),
        )
    finally:
        if committed is not None:
            tasks.work.finish_agent(pid, committed["id"], thinking)
    if committed is not None:
        return
    if not reply["text"] or not reply["reported"]:
        raise RuntimeError("主会话未能完成回复，未派出开发任务。请检查模型连接后重试。")
    store.add_message(sid, "assistant", redact_secrets(reply["text"]), reasoning=thinking.text(),
                      events=thinking.activity(), reply_to=mid, elapsed_seconds=reply["elapsed_seconds"], agent_base=source.base)
    return None


def respond_to_project(tasks, session, request, binding, thinking, links):
    """Conversation and queued work use the same source message and survive window closure."""
    store = tasks.sessions
    sid, mid = session["id"], request["messageId"]
    with store.reply_slot(sid) as acquired:
        if not acquired:
            raise ValueError("主会话仍在回复上一条消息，稍后可重试。")
        full = store.get(sid)
        if not full or any(m.get("reply_to") == mid for m in full["messages"]):
            return None
        if full.get("visibility") == "archived" or full.get("workflow_id") != session.get("workflow_id"):
            raise ValueError("会话归属或工作流已改变。")
        return _respond(tasks, full, request, binding, thinking, links)
