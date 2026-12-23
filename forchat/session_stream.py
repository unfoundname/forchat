"""Run a session turn through the existing worker runtime and stream its activity."""
from __future__ import annotations

import json
from pathlib import Path
from queue import Empty, SimpleQueue
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Any

from .chat_providers import resolve_chat_turn
from .note_library import note_config_path, pet_notes_state
from .note_library_http import NOTES_PLUGIN
from .plugins import load_plugins
from .primitives.runtime_images import image_message
from .project_task_input import attachment_bytes
from .run_events import follow_run_events
from .session_attachments import MAX_ATTACHMENTS, MAX_TOTAL_MEDIA_BYTES, attachment_display_name
from .session_http import personal_dispatch_tools, session_workflow_tools
from .session_store import DOT_SESSION, SessionStore
from .skills import parse_skill
from .tool_bridge import bind_tool_context
from .tools.create_worker import bind_worker_form
from .tools.dot_automations import bind_dot_automations, dot_automations
from .tools.dot_projects import dot_projects
from .tools.memory import bind_session_memory

WORKFLOW = Path("examples/internal_workflows/discussion/workflow.json")
PROJECT_SESSION = WORKFLOW.parent.parent / "project-session" / "workflow.json"
REPLY_TIMEOUT = 150


def _pet_tools(manager, registry) -> dict:
    for name in (NOTES_PLUGIN, "pet"):
        manifest = registry.get(name)
        if not manifest or manifest.get("enabled") is False:
            return {}
    if not any(plugin.name == "pet" and "pet_inbox" in plugin.tools for plugin in load_plugins(registry.sources.get("pet", registry.root))):
        return {}
    return bind_tool_context("pet_inbox", pet_notes_state, note_config_path(manager.runs_root.parent))


def _request_message(handler: Any) -> tuple[str | None, dict | None]:
    size = int(handler.headers.get("Content-Length", "0"))
    if not 0 <= size <= 4096:
        handler.close_connection = True
        raise ValueError("回复请求内容过大")
    payload = json.loads(handler.rfile.read(size)) if size else {}
    if not isinstance(payload, dict):
        raise ValueError("无效的回复请求")
    message_id = payload.get("message_id")
    if message_id is not None and (not isinstance(message_id, str) or len(message_id) > 80):
        raise ValueError("无效的消息 ID")
    selection = None
    if "provider_id" in payload or "model" in payload:
        selection = {"provider_id": payload.get("provider_id"), "model": payload.get("model")}
    return message_id, selection


def _stage_turn_media(store: SessionStore, session_id: str, history: list[dict], seed: Path) -> dict[str, Path]:
    staged = {}
    remaining = MAX_TOTAL_MEDIA_BYTES
    for message in reversed(history):
        if message["role"] != "user":
            continue
        for attachment in message.get("attachments", []):
            if len(staged) == MAX_ATTACHMENTS:
                return staged
            if attachment["kind"] not in ("image", "audio"):
                continue
            try:
                name, _, content = attachment_bytes(store, session_id, attachment)
            except ValueError:
                continue
            if len(content) > remaining:
                continue
            relative = Path("attachments") / name
            target = seed / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            staged[attachment["id"]] = relative
            remaining -= len(content)
    return staged


def _input(history: list[dict], seed: Path, store: SessionStore, session_id: str) -> list[dict]:
    if len(history) > 40 and history[0].get("session_context"):
        history = [history[0], *history[-39:]]
    else:
        history = history[-40:]
    staged = _stage_turn_media(store, session_id, history, seed)
    result = []
    for message in history:
        if message["role"] not in ("user", "assistant"):
            continue
        content = [message["text"]]
        images = []
        for index, attachment in enumerate(message.get("attachments", []), 1):
            label = attachment_display_name(attachment["name"], attachment["kind"])
            if attachment["kind"] == "text":
                pointer = ""
                if message is history[-1]:
                    relative = Path("attachments") / f"{index}.txt"
                    target = seed / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(attachment["text"].encode("utf-8"))
                    pointer = f" (workspace file: {relative.as_posix()})"
                content.append(f"[Text attachment: {label}; id={attachment['id']}{pointer}]\n{attachment['text']}")
            else:
                relative = staged.get(attachment["id"])
                pointer = f"; workspace file: {relative.as_posix()}" if relative else ""
                if attachment["kind"] == "audio":
                    content.append(f"[Audio recording: {label}; id={attachment['id']}{pointer}; no transcript supplied]")
                    continue
                content.append(f"[Image attachment: {label}; id={attachment['id']}{pointer}]")
                if relative and message is history[-1]:
                    visual = image_message(f"@@IMAGE:{seed / relative}@@")
                    if visual:
                        images.extend(part for part in visual["content"] if part["type"] == "image_url")
        text = "\n\n".join(part for part in content if part)
        if text or message is history[-1]:
            result.append({"role": message["role"], "content": [{"type": "text", "text": text}, *images]
                           if images else text})
    return result


def _send_events(handler: Any):
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
    handler.send_header("Cache-Control", "no-cache")
    handler.send_header("Connection", "close")
    handler.end_headers()
    connected = True

    def send(payload: dict):
        nonlocal connected
        if not connected:
            return
        try:
            frame = json.dumps(payload, ensure_ascii=False)
            handler.wfile.write(f"data: {frame}\n\n".encode("utf-8"))
            handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            connected = False

    return send


def run_session_turn(
    manager: Any, storage: Path, history: list[dict], send, model: str | None, workflow_id: str | None,
    dispatch_tools: dict, store: SessionStore, session_id: str, chat_provider=None, *, project_context=None,
) -> dict:
    started_at = monotonic()
    pending: SimpleQueue[dict] = SimpleQueue()
    reasoning: list[str] = []
    events = []
    latest_text = ""
    final_answer = ""
    run_id = None
    interrupted = False
    reported = False
    host_access = project_context is None and history[-1].get("access_mode") == "full"
    blocked = [] if host_access else ["bash"]
    for personal_tool in (dot_projects, dot_automations):
        if personal_tool.__name__ not in dispatch_tools:
            blocked.append(personal_tool.__name__)

    def flush():
        while True:
            try:
                payload = pending.get_nowait()
            except Empty:
                return
            if payload.get("reasoning"):
                reasoning.append(payload["delta"])
            if event := payload.get("event"):
                events.append(event)
            send(payload)

    try:
        with TemporaryDirectory(prefix="forchat-reply-") as temporary:
            seed = Path(temporary)
            root = Path(__file__).resolve().parents[1]
            if not (root / WORKFLOW).is_file():
                root = Path.cwd()
            interaction_skills = None
            if session_id == DOT_SESSION:
                manifest = root / "skills" / "grilling" / "SKILL.md"
                skill = parse_skill(manifest.read_text(encoding="utf-8"), manifest, require_name=True)
                interaction_skills = {skill.name: skill.body}
            package = WORKFLOW
            messages = _input(history, seed, store, session_id)
            tools = dict(dispatch_tools)
            if project_context is not None:
                package = PROJECT_SESSION
                messages.insert(0, {"role": "user", "content": project_context})
            else:
                tools.update(session_workflow_tools(workflow_id, manager, history, personal=session_id == DOT_SESSION))
                tools.update(bind_worker_form(lambda form: pending.put({
                    "event": {"type": "worker_form", "form": form},
                })))
            started = manager.start_interaction(
                root / package, storage, messages, seed=seed, model=model,
                **({"chat_provider": chat_provider} if chat_provider is not None else {}),
                on_delta=lambda text, thought: pending.put({"delta": text, "reasoning": thought}),
                allow_host_access=host_access,
                blocked_external_tools=tuple(blocked),
                interaction_skills=interaction_skills,
                interaction_tools=tools,
            )
        run_id = started["id"]
        timeout = 270 if project_context is not None else REPLY_TIMEOUT
        for event in follow_run_events(Path(started["run_dir"]), timeout=timeout, flush=flush):
            flush()
            kind = event.get("type")
            if kind == "assistant_message":
                latest_text = event.get("text", "")
            elif kind == "report":
                report = event.get("report") or {}
                if summary := report.get("summary"):
                    final_answer = summary
            elif kind == "worker_done":
                reported = event.get("reported") is True
                interrupted = event.get("reason") not in ("stop", None)

            if kind == "assistant_message" or (
                kind in ("tool_call", "tool_result", "tool_denied", "tool_rejected", "tool_error")
                and event.get("tool") != "report"
            ):
                events.append(event)
                send({"event": event})
    except TimeoutError:
        if run_id:
            manager.stop(run_id)
        interrupted = True
    finally:
        flush()

    answer = (final_answer or (latest_text if not interrupted else "")).strip()
    if not answer and (events or reasoning):
        answer = "回复未完成，已保存本次记录。"
    if answer and answer != latest_text.strip():
        send({"delta": answer, "reasoning": False})
    return {
        "text": answer, "reasoning": "".join(reasoning), "events": events,
        "elapsed_seconds": monotonic() - started_at, "reported": reported,
    }


def stream_reply(handler: Any, store: SessionStore, manager: Any, session_id: str, model: str | None = None,
                 *, automations=None, settings=None) -> None:
    try:
        message_id, selection = _request_message(handler)
    except (ValueError, UnicodeError):
        handler._json(400, {"error": "无效的回复请求"})
        return
    with store.reply_slot(session_id) as acquired:
        if not acquired:
            handler._json(409, {"error": "当前会话正在回复"})
            return
        session = store.get(session_id)
        if session is None:
            handler._json(404, {"error": "session not found"})
            return
        history = session["messages"]
        target = next((index for index in range(len(history) - 1, -1, -1)
                       if history[index]["role"] == "user" and (message_id is None or history[index]["id"] == message_id)), None)
        if target is None:
            handler._json(400, {"error": "没有需要回复的消息"})
            return
        source = history[target]["id"]
        existing = next((message for message in history if message.get("reply_to") == source), None)
        if existing:
            send = _send_events(handler)
            send({"done": True, "message": existing, "reasoning": existing.get("reasoning", "")})
            return
        try:
            selected_model, chat_provider = resolve_chat_turn(settings.data if settings else {}, selection, getattr(settings, "services", None))
        except ValueError as exc:
            handler._json(400, {"error": str(exc)})
            return
        send = _send_events(handler)
        try:
            personal_tools = bind_session_memory(
                store.root, session, store.list_projects(), history[target]["text"],
                project_tasks=getattr(manager, "project_tasks", None),
                history=history[:target],
                write_guard=lambda: store.current_turn_write(session_id, source),
            )
            if session_id == DOT_SESSION:
                personal_tools.update(personal_dispatch_tools(manager, store, source, session.get("workflow_id")))
                if automations is not None:
                    personal_tools.update(bind_dot_automations(automations))
                    personal_tools.update(_pet_tools(manager, automations.registry))
            reply = run_session_turn(
                manager, store.root / "replies" / session_id, history[:target + 1],
                send, selected_model or model, session.get("workflow_id"), personal_tools, store, session_id,
                chat_provider=chat_provider,
            )
            if not reply["text"]:
                send({"error": "模型回复失败"})
                return
            saved = store.add_message(session_id, "assistant", reply["text"], reasoning=reply["reasoning"],
                                      events=reply["events"], reply_to=source,
                                      elapsed_seconds=reply["elapsed_seconds"])
            send({"done": True, "message": saved, "reasoning": reply["reasoning"]})
        except Exception:
            send({"error": "会话回复暂时无法完成"})
