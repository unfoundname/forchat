"""Prepare reusable rules in the same store that powers Dot's Automations page."""
from __future__ import annotations

import json
from contextvars import ContextVar

from ..registry import tool
from ..tool_bridge import bind_tool_context


_service = ContextVar("dot_automations_service", default=None)


@tool(
    description=(
        "在个人 Dot 会话查询自动化规则或创建一条待启用规则。用户明确要求建立长期自动化时用 draft；"
        "一次性任务不要建规则。先用 list 检查是否已有相同规则。草稿保存在「你的 Dot → 自动化」，"
        "用户可在页面试运行并启用。浏览器由用户点击触发，消息由外部 Webhook 投递，定时按桌面本地时间。"
        "选择 workflow 时先用 dot_projects 的 inventory 核对已启用工作流 ID。"
    ),
    params={"operation": "list 或 draft。", "rule": "draft 填对象：name，source（browser、schedule、webhook），"
            "action（inbox、dot、workflow），instruction；workflow 动作另填 workflow ID，schedule 另填 time（HH:MM）和 weekdays_only。"},
)
def dot_automations(operation: str, rule: dict | None = None) -> str:
    service = _service.get()
    if service is None:
        raise ValueError("自动化管理仅在个人 Dot 会话可用")
    if operation == "list" and rule is None:
        result = service.store.rules()
    elif operation == "draft" and isinstance(rule, dict):
        allowed = {"name", "source", "action", "workflow", "instruction", "time", "weekdays_only"}
        if rule.keys() - allowed:
            raise ValueError("规则含有不支持的字段")
        result = service.save_rule({**rule, "enabled": False})
    else:
        raise ValueError("请选择 list，或用 draft 提交规则")
    return json.dumps(result, ensure_ascii=False)


def bind_dot_automations(service):
    return bind_tool_context(dot_automations.__name__, _service, service)
