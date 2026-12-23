"""Propose an editable worker draft form to the ordinary conversation."""
from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from uuid import uuid4

from ..registry import tool
from ..tool_bridge import ExternalTools, bind_tool_context
from ..worker_forms import DEFAULT_BUDGET, worker_form_values

_present: ContextVar[Callable[[dict], None] | None] = ContextVar("show_worker_form", default=None)


@tool(
    description=(
        "在当前会话显示预填的 Worker 草稿表单。用户明确要创建一个 Worker 时调用，"
        "让用户在原消息中调整字段并保存。这个调用仅展示草稿，提交表单才生成模板文件。"
        "把 Worker 职责限定为可以单独验收的动作，写清开工输入、明确产物和可复验的通过条件。"
        "工具只填已知的工具名。提示词描述执行步骤和报告要求，路径和项目参数留给实际派发。"
        "已有模板负责同一交付物时优先补全它；只有独立的子交付或签发责任才创建新模板。"
        "如果是动效验收，给出操作步骤、固定采样时点、帧拼图和逐项结论。"
    ),
    params={
        "name": "Worker 的显示名称。",
        "description": "可独立交付的一项职责。",
        "inputs": "开工所需的输入，可分行。",
        "outputs": "可在工作区核对的产物，可分行。",
        "acceptance": "逐项、可复验的通过条件。",
        "role": "执行步骤与报告要求。",
        "tools": "如 page_interact、page_screenshot、image_montage、run_checks 等，按需要选择。",
        "budget": "可选，含整数 tokens 和 wall_seconds，省略则为 40000 token、600 秒。",
    },
)
def create_worker(
    name: str, description: str, inputs: str, outputs: str, acceptance: str, role: str,
    tools: list[str] | None = None, budget: dict | None = None,
) -> str:
    present = _present.get()
    if present is None:
        raise ValueError("Worker 表单只在普通会话中可用。")
    values = worker_form_values({
        "name": name, "description": description, "inputs": inputs, "outputs": outputs,
        "acceptance": acceptance, "role": role, "tools": [] if tools is None else tools,
        "budget": DEFAULT_BUDGET if budget is None else budget,
    })
    form_id = f"wf-{uuid4().hex[:16]}"
    present({"id": form_id, "values": values})
    return f"已展示 Worker 草稿表单 {form_id}。请提示用户检查后保存。"


def bind_worker_form(present: Callable[[dict], None]) -> ExternalTools:
    return bind_tool_context(create_worker.__name__, _present, present)
