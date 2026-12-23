"""A single Worker dispatch path. Observers see receipts, projections affect context only."""

from __future__ import annotations

import json
from concurrent.futures import Future
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from time import perf_counter
from uuid import uuid4

from ..secrets_runtime import redact_secrets
from ..text import clip_text
from ..tool_outcomes import outcome_fields
from ..tool_output import ToolOutput
from .agent_scope import AgentScope, ExtensionError
from .file_versions import file_context
from .runtime_images import append_image_evidence, image_markers, read_operation
from .runtime_pause import wait_for_control
from .tool_context import prune_current, tool_context
from .tool_program import ProgramError, ToolProgram

_receipt: ContextVar[_Invocation | None] = ContextVar("current_tool_receipt", default=None)


def capture_outcome(worker, call_id, status):
    """Use the committed classification, even for a nested/synchronous child with the same call id."""
    active = _receipt.get()
    if active and active.agent.worker is worker and active.call["id"] == call_id:
        active.receipt.update(tool_execution=status["tool_execution"], action_result=status["action_result"])
        for key in ("result_ref", "value", "error_code"):
            if key in status:
                active.receipt[key] = status[key]


def record_rejection(runtime, worker, name, call_id, reason, result, *, before_call=False):
    runtime.log.append(
        "tool_rejected",
        worker_id=worker.id,
        delivery=worker.delivery,
        tool=name,
        tool_call_id=call_id,
        reason=reason,
        detail=clip_text(redact_secrets(result), 800),
        before_call=before_call,
    )
    status = "invalid" if reason.startswith("invalid") else "denied"
    capture_outcome(worker, call_id, {"tool_execution": status, "action_result": status})
    return result


def _event(agent, kind, call, **fields):
    agent.runtime.log.append(
        kind,
        worker_id=agent.worker.id,
        delivery=agent.worker.delivery,
        scope_id=agent.info["scope_id"],
        tool=call["name"],
        tool_call_id=call["id"],
        **fields,
    )


def _hook(agent, handler, stage, data):
    try:
        response = handler({"kind": stage, **data})
        if response is None or stage == "result":
            return None
        field = "deny" if stage == "before" else "context"
        if isinstance(response, dict) and set(response) == {field}:
            value = response[field]
            if isinstance(value, str) and value.strip():
                return value
        raise ExtensionError("工具管线回执格式错误")
    except ExtensionError as exc:
        _event(
            agent, "tool_pipeline_error", data, stage=stage, provider=handler.binding.provider, error=str(exc)
        )
        if stage == "before":
            return "工具执行前检查未完成，本次没有执行"
        return None


def _denied(agent, call, reason, message):
    from .tool_receipt import record_tool_result

    _event(agent, "tool_call", call, arguments={}, blocked=True)
    return record_tool_result(
        agent.runtime, agent.worker, call["name"], "错误：" + message, call_id=call["id"], rejection=reason
    )


def _invoke(agent, tpl, call, messages, data, receipt, report_only, recovery):
    runtime, worker = agent.runtime, agent.worker
    if call["name"] == "run_code" and "run_code" not in agent.info["tools"]:
        return _denied(agent, call, "not_in_whitelist", "当前 Worker 没有可组合的工具")
    if interrupt := runtime._worker_interrupt_reason(worker):
        return record_rejection(
            runtime, worker, call["name"], call["id"], interrupt, "工具未执行：当前 Worker 已停止。"
        )
    if worker.repair_progress.get("stalled"):
        return _denied(agent, call, "repair_stalled", "返修连续无进展，已停止执行后续工具")
    if report_only and call["name"] != "report":
        return _denied(agent, call, "report_only", "纠正轮只允许 report")
    if recovery is not None and (previous := recovery.tool_result(call)) is not None:
        receipt["reused"] = True
        return previous
    worker.steps += 1
    if tpl.max_steps and worker.steps > tpl.max_steps:
        runtime.log.append("worker_max_steps", worker_id=worker.id, steps=worker.steps, limit=tpl.max_steps)
        runtime._request_stop(worker.id)
        return _denied(agent, call, "max_steps", f"Worker 已达到 max_steps={tpl.max_steps}")
    if (data["source"] != "model" or agent.bindings.tools is not None) and call["name"] not in agent.info[
        "tools"
    ]:
        return _denied(agent, call, "not_in_whitelist",
                       f"当前 Worker 的模板或服务配置没有开放 {call['name']}。请使用本轮可用工具，或说明缺少的能力。")
    for handler in agent.pipeline:
        if note := _hook(agent, handler, "before", data):
            _event(agent, "tool_pipeline_denied", call, provider=handler.binding.provider)
            return _denied(agent, call, "plugin_denied", clip_text(note, 800))
    if interrupt := runtime._worker_interrupt_reason(worker):
        return record_rejection(
            runtime, worker, call["name"], call["id"], interrupt, "工具未执行：当前 Worker 已停止。"
        )
    return runtime._execute_tool(worker, tpl, call, messages)


@dataclass
class _Invocation:
    agent: AgentScope
    call: dict
    data: dict
    parallel: bool = False
    projected: bool = False
    receipt: dict = field(default_factory=dict)
    future: Future | None = None
    settle: object = None
    result: str = ""


def is_parallel_safe(external, name):
    tool = external.get(name)
    return bool(tool and getattr(tool[1], "parallel_safe", False) is True)


def current_jobs(worker):
    item = _receipt.get()
    return item.agent.jobs if item and item.agent.worker is worker else None


def background_options(worker, name, args):
    if name != "bash" or "background" not in args:
        return args, False
    options = dict(args)
    background = options.pop("background")
    jobs = current_jobs(worker)
    if type(background) is not bool or (background and (not jobs or "wait" not in jobs.agent.info["tools"])):
        raise ValueError("background 需为布尔值且当前 Worker 可用 wait。")
    return options, background and "preview" not in options


def _same_delivery_job(item, worker):
    """A pending operation has no output proof yet. Return its handle, never a PASS."""
    if not item or item.call["name"] != "bash" or item.agent.worker is not worker:
        return None
    runtime = item.agent.runtime
    jobs = item.agent.jobs.active
    if not jobs or not runtime._coalesce_commands(worker):
        return None
    command = item.data["arguments"].get("command")
    return next((key for key, job in jobs.items()
                 if job.item.data["arguments"].get("command") == command), None)


def run_operation(worker, implementation, perform, settle, *, background=False):
    """Only the actual external call leaves the Worker thread, never its policy or effect commit."""
    item = _receipt.get()
    if item is not None and (job_id := _same_delivery_job(item, worker)):
        from .tool_receipt import record_tool_result

        return record_tool_result(
            item.agent.runtime, worker, "bash",
            f'同一命令正在执行。用 wait(job_ids=["{job_id}"]) 收取唯一执行结果，按当前提交核对回执。',
            call_id=item.call["id"],
            command_status={"joined_job": job_id, "tool_execution": "ok", "action_result": "pending"},
        )
    if background:
        if not item or item.agent.worker is not worker:
            return "错误：后台命令需要活跃的 Worker。"
        child = _Invocation(item.agent, item.call, dict(item.data), settle=settle)
        key = item.agent.jobs.start(child, perform)
        item.receipt.update(tool_execution="ok",action_result="pending",value={"job_id":key,"status":"running"})
        return f"已启动后台命令 {key}，完成时会自动通知。等待用 wait(job_ids=[\"{key}\"])，无需轮询。"
    if (
        item
        and item.agent.worker is worker
        and item.parallel
        and implementation
        and getattr(implementation[1], "parallel_safe", False) is True
    ):
        item.settle = settle
        item.future = item.agent.tool_pool.submit(copy_context().run, perform)
        return None
    return settle(perform())


def _groups(agent, tpl, calls, source):
    group: list[_Invocation] = []
    for call in calls:
        try:
            args = json.loads(call["arguments"] or "{}")
        except (TypeError, ValueError, RecursionError):
            args = None
        name = call["name"]
        data = {"source": source, "name": name, "id": call["id"], "arguments": args}
        if source == "program":
            data["program_id"] = call["program_id"]
        item = _Invocation(agent, call, data)
        safe = (
            agent.parallelism > 1
            and isinstance(args, dict)
            and is_parallel_safe(agent.runtime.external, name)
            and (name != "read" or read_operation(tpl, args) == "read")
        )
        if group and (not safe or len(group) >= agent.parallelism):
            yield group
            group = []
        if safe:
            group.append(item)
        else:
            yield [item]
    if group:
        yield group


def _failure(item, exc):
    error = redact_secrets(f"{type(exc).__name__}: {exc}")
    _event(item.agent, "tool_error", item.call, error=error)
    item.result = "错误：" + error
    item.receipt.update(tool_execution="failed", action_result="failed")


def _start(item, tpl, messages, report_only, recovery):
    agent = item.agent
    runtime, worker = agent.runtime, agent.worker
    if worker.report is None:
        wait_for_control(runtime, worker)
    runtime._beat(worker.id)
    token = _receipt.set(item)
    try:
        item.result = _invoke(agent, tpl, item.call, messages, item.data, item.receipt, report_only, recovery)
    except Exception as exc:
        _failure(item, exc)
    finally:
        _receipt.reset(token)


def settle_output(item):
    agent, call, data, receipt = item.agent, item.call, item.data, item.receipt
    if item.future is not None:
        token = _receipt.set(item)
        try:
            from ..subproc import Cancelled
            if item.future.cancelled() or isinstance(item.future.exception(),Cancelled):
                from .tool_receipt import record_tool_result
                item.result=record_tool_result(agent.runtime,agent.worker,call["name"],
                    "错误：已取消（任务已停止）",call_id=call["id"],refusal="cancelled")
            else:
                item.result = item.settle(item.future.result())
        except Exception as exc:
            _failure(item, exc)
        finally:
            _receipt.reset(token)
    result = item.result
    if "tool_execution" not in receipt:
        receipt.update(outcome_fields(call["name"], data, {"result": result}))
    recoverable = "result_ref" in receipt and "compress" in agent.info["tools"]
    content = result if data["source"] == "program" else tool_context(call, result, recoverable=recoverable)
    final = {**data, **receipt, "content": content}
    if receipt["tool_execution"] == "ok" and receipt["action_result"] in (
        "passed",
        "ready",
        "empty",
        "expected_negative",
        "unknown",
    ):
        for handler in reversed(agent.pipeline):
            if display := _hook(agent, handler, "after", {**final, "content": content}):
                content = tool_context(call, display)
                item.projected = True
                _event(agent, "tool_context_projected", call, provider=handler.binding.provider)
    if not (receipt.get("action_result")=="pending" and isinstance(receipt.get("value"),dict)
            and receipt["value"].get("job_id")):
        for handler in agent.pipeline:
            _hook(agent, handler, "result", final)
    return content


def _complete(item, messages, images, replies):
    content=settle_output(item)
    agent, call, data, receipt = item.agent,item.call,item.data,item.receipt
    result=item.result
    runtime=agent.runtime
    recoverable="result_ref" in receipt and "compress" in agent.info["tools"]
    if data["source"] == "program":
        replies.append({"name": call["name"], "id": call["id"], "content": content, **receipt})
        return result
    if data["source"] == "model" and not item.projected:
        content = file_context(runtime, agent.worker, call, data["arguments"], receipt, content, messages)
    if recoverable:
        content = prune_current(runtime, agent.worker, call, content, receipt)
    messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
    replies.append({"name": call["name"], "id": call["id"], "content": content, **receipt})
    for part in image_markers(call["name"], result):
        if (image := runtime._image_message(part)) is not None:
            images.append(image)
    return result


def execute_batch(agent, tpl, calls, messages, *, source, report_only, recovery):
    """Dispatch contiguous safe calls together. Commit and publish in model order."""
    images: list[dict] = []
    replies: list[dict] = []
    for group in _groups(agent, tpl, calls, source):
        began = perf_counter()
        for item in group:
            item.parallel = len(group) > 1
            _start(item, tpl, messages, report_only, recovery)
            report_only = report_only or bool(agent.worker.report_draft.get("report_only"))
        for item in group:
            result = _complete(item, messages, images, replies)
        scheduled = [item.call["id"] for item in group if item.future is not None]
        if len(scheduled) > 1:
            agent.runtime.log.append(
                "tools_parallel",
                worker_id=agent.worker.id,
                delivery=agent.worker.delivery,
                source=source,
                call_ids=scheduled,
                width=len(scheduled),
                seconds=round(perf_counter() - began, 6),
            )
    append_image_evidence(messages, images)
    return replies, result


def workflow_action(worker, name, args, *, trigger):
    """A workflow can invoke a tool only through the caller's own grants and step budget."""
    active = _receipt.get()
    if not active or active.agent.worker is not worker or active.data["source"] not in ("model", "agent"):
        return None, ""
    agent = active.agent
    call = {"id": trigger + "-" + uuid4().hex, "name": name, "arguments": json.dumps(args, ensure_ascii=False)}
    replies, result = execute_batch(agent, agent.runtime.wf.workers[worker.template], [call], [],
                                    source=trigger, report_only=False, recovery=None)
    return replies[0], result


def program_query():
    current = _receipt.get()
    return current is not None and current.data["source"] == "program"


def nested_fields(worker):
    current = _receipt.get()
    if current and current.agent.worker is worker:
        if "job_id" in current.data:
            return {k:current.data[k] for k in ("job_id","cancel_requested") if k in current.data}
        if current.data["source"] == "program":
            return {"program_id": current.data["program_id"]}
        if current.data["source"] not in ("model", "agent"):
            return {"trigger": current.data["source"]}
    return {}


def program_tools(external, tpl, names):
    """The program is a consumer of its Worker's grants, never an extra privilege."""
    return [
        name
        for name in names
        if not name.startswith("_")
        and name in tpl.tools
        and is_parallel_safe(external, name)
        and name != "run_code"
    ]


def run_program(worker, tpl, args):
    current = _receipt.get()
    if not current or current.agent.worker is not worker or current.data["source"] == "program":
        return "错误：PTC 必须在当前 Worker 内调用，不能嵌套"
    if set(args) != {"code"}:
        return "错误：run_code 只接受 code"
    agent = current.agent
    rt = agent.runtime
    allowed = program_tools(rt.external, tpl, agent.info["tools"])
    uid = uuid4().hex
    count = volume = 0
    missing = {}
    started = perf_counter()
    _event(agent, "program_started", current.call, program_id=uid)

    def invoke(requests):
        nonlocal count, volume
        calls: list[dict] = []
        for name, params in requests:
            if name not in allowed or (name == "read" and read_operation(tpl, params) != "read"):
                raise ProgramError("只能调用本 Worker 已允许的文本查询工具")
            calls.append(
                {
                    "id": f"ptc-{uid}-{count + len(calls) + 1}",
                    "name": name,
                    "program_id": uid,
                    "arguments": json.dumps(params, ensure_ascii=False, allow_nan=False),
                }
            )
        replies, _ = execute_batch(agent, tpl, calls, [], source="program", report_only=False, recovery=None)
        count += len(replies)
        values = []
        for item in replies:
            value = item["content"]
            volume += len(value)
            payload = item.get("value")
            if item["tool_execution"] != "ok":
                if (item["name"] == "read" and item["tool_execution"] == "failed"
                        and isinstance(payload, dict) and payload.get("state") == "missing"):
                    missing[payload["path"]] = payload["suggestions"]
                else:
                    raise ProgramError(f"{item['name']} 调用未完成：{clip_text(value, 480)}")
            if item["name"] == "glob":
                value = "\n".join(payload["paths"]) if payload is not None else value.partition("\n")[2]
            values.append(ToolOutput(value, payload) if payload is not None else value)
        return values

    program=ToolProgram(allowed, invoke, lambda: bool(rt._worker_interrupt_reason(worker)))
    try:
        result = program.run(args["code"])
        ok = True
    except ProgramError as exc:
        result = f"错误：PTC {exc}"
        ok = False
    if missing and ok:
        notice = "部分读取缺失，以下路径未取得内容，附相近名称：" + clip_text(json.dumps(missing,ensure_ascii=False), 1200)
        result = ToolOutput(notice + "\n" + result, {"complete":False, "missing":missing})
    _event(
        agent,
        "program_finished",
        current.call,
        program_id=uid,
        calls=count,
        reused_reads=program.reused,
        **({"missing_files":list(missing)} if missing else {}),
        input_chars=volume,
        output_chars=len(result),
        passed=ok,
        seconds=round(perf_counter() - started, 6),
    )
    return result
