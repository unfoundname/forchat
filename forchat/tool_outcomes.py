"""Separate execution of a tool from a command's exit status and the project's verdict."""
from __future__ import annotations

import re

from .command_result import command_outcome, shell_receipt


def _action(tool, call, event):
    """Classify the requested action, never arbitrary text in a file or command output."""
    args = call.get("arguments")
    args = args if isinstance(args, dict) else {}
    result = str(event.get("result") or "")
    if tool == "board" and not result.startswith("错误"):
        return "ok"
    if tool == "report" and result.startswith(("报告已收下", "已记录未完成项，本轮仍在进行")):
        return "pending"
    if tool in ("bash", "command"):
        command = args.get("command")
        # Reconcile an older stringified argv receipt, without overriding
        # a deliberate refusal, failed output check or failed negative probe.
        if (event.get("passed") is False and event.get("exit_code") is None
                and isinstance(command, str) and command.lstrip().startswith("[")
                and not event.get("delivery_command") and event.get("expected_exit") == 0
                and (shell_receipt(command, event) or {}).get("exitCode") == 0):
            return "ok"
        if type(event.get("passed")) is bool:
            return "ok" if event["passed"] else "failed"
        if receipt := shell_receipt(command, event):
            if args.get("expected_exit") and not isinstance(args.get("expected_diagnostic"), str):
                return "unknown"
            return "ok" if command_outcome(args, receipt)["passed"] else "failed"
        return "failed" if result.startswith("错误") else "unknown"
    if event.get("passed") is False or result.startswith("错误"):
        return "failed"
    if tool == "run_checks":
        return "ok" if result.startswith("验收总结果：PASS") else "failed"
    if tool in ("wait", "wait_workers") and (re.search(r"(?m)^- \S+：(?:未合并|已收回执，暂缓合并)", result)
                                               or "本次等待时长已到" in result):
        return "pending"
    if tool in ("dispatch", "spawn_batch") and re.search(r"(?m)^失败[:：]", result):
        return "failed"
    if tool == "report":
        return "ok" if result.startswith("report 已记录") else "failed"
    if tool == "start_work":
        return "ok" if result.startswith("方案已接收，") else "unknown"
    if event.get("passed") is True or tool in {
        "read", "read_image", "write", "edit", "write_file", "edit_file", "glob", "grep", "rename",
        "inspect", "send", "send_worker", "dispatch", "spawn", "spawn_batch", "wait", "wait_workers",
        "contract", "memory", "browser", "page_interact", "page_text", "page_layout", "write_artifact", "compress", "run_code",
    }:
        return "ok" if result else "unknown"
    return "unknown"


def check_observation(items):
    """A failed assertion has an exit code. A check that didn't run does not."""
    if not items:
        return None
    if any(item.get("status") == "not_run" or type(item.get("exit_code")) is not int for item in items):
        return "check_unavailable"
    if any(item.get("status") == "fail" or item["exit_code"] != 0 for item in items):
        return "check_failed"
    return "passed"


def action_result(tool, call, event):
    if event.get("action_result"):
        return event["action_result"]
    result = str(event.get("result") or "")
    if event.get("refusal"):
        return event["refusal"]
    state = _action(tool, call, event)
    if state == "pending":
        return state
    if (tool in ("read", "read_file") and event.get("passed") is not False
            and (event.get("result") == "" or result.startswith(("（已到文件末尾，", "（空文件：")))):
        return "empty"
    if tool in ("bash", "command"):
        if event.get("preview"):
            return "ready" if state == "ok" else "unavailable"
        args = call.get("arguments")
        args = args if isinstance(args, dict) else {}
        if state == "ok":
            return "expected_negative" if event.get("expected_exit", args.get("expected_exit")) else "passed"
        receipt = shell_receipt(args.get("command"), event)
        if type(event.get("exit_code")) is int or receipt is not None:
            return "command_failed" if state == "failed" else state
    if tool == "run_checks":
        if observed := event.get("check_observation"):
            if observed != "passed":
                return observed
        if result.startswith("验收总结果：FAIL"):
            if "以下独立检查未执行" in result or ": FAIL（" in result:
                return "check_unavailable"
            if any(word in result[:180] for word in ("检查期间发生变化", "无法签收")):
                return "receipt_invalid"
            return "check_failed"
    if state == "failed":
        if result.startswith(("错误：策略拒绝", "错误：主控只能", "错误：该验收范围已冻结",
                              "错误：请用 $p = Start-Process", "错误：命令超出", "错误：输出不可写")):
            return "denied"
        if result.startswith(("错误：无法执行本地自测", "错误：参数不是合法", "错误：report 未知字段", "错误：edits[",
                              "错误：截图名需要", "错误：浏览器操作失败，ValueError: 该动作不支持")):
            return "invalid"
        if result.startswith(("错误：命令超时", "错误：已取消", "错误：无法执行 ", "错误：沙箱不可用")):
            return "unavailable"
    return "passed" if state == "ok" else state


def tool_execution(tool, call, event, *, action=None):
    """Historical events can be re-read without mutating signed delivery records."""
    if event.get("tool_execution"):
        return event["tool_execution"]
    effect = action or action_result(tool, call, event)
    if effect == "cancelled" and event.get("cancel_requested") and event.get("job_id"):
        return "ok"
    if effect in ("passed", "expected_negative", "ready", "empty", "command_failed", "check_failed"):
        return "ok"
    if effect in ("pending", "denied", "invalid", "unknown"):
        return effect
    return "failed"


def outcome_fields(tool, call, event):
    action = action_result(tool, call, event)
    if (action == "unavailable" and event.get("cancel_requested") and event.get("job_id")
            and str(event.get("result") or "").startswith("错误：已取消")):
        action = "cancelled"
    return {"tool_execution": tool_execution(tool, call, event, action=action), "action_result": action}


def goal_result(action):
    if action in ("pending", "unknown"):
        return action
    if action == "empty":
        return "unknown"
    return "ok" if action in ("passed", "expected_negative", "ready") else "failed"
