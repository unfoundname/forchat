"""The ordinary conversation's editor for a selected workflow definition."""
from __future__ import annotations

import json
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from .. import registry
from ..project_task_input import task_source_attachments
from ..run_definition import load_definition
from ..skills import available_skills
from ..template_inventory import workflow_templates, workflow_worker_detail
from ..tool_bridge import ExternalTools, bind_tool_context
from ..workflow_registry import WorkflowRegistry
from ..workflow_revision import revise_workflow_node


@dataclass(frozen=True)
class _WorkflowSelection:
    catalog: WorkflowRegistry
    workflow_id: str | None
    text_attachments: dict[str, str]
    library: Path | None


_selection: ContextVar[_WorkflowSelection | None] = ContextVar(
    "workflow_editor_selection", default=None,
)


@registry.tool(
    description=(
        "查看会话选中的工作流定义，或对其中一个已有 worker 模板保存独立草稿。"
        "讨论或诊断时用 inspect：先看节点和派发关系，再看具体节点的生效配置、原始配置与版本摘要。"
        "明确收到编辑请求后才用 draft，沿用 inspect 返回的 baseDigest，只改目标节点需要改的字段。"
        "接入 Skill 时先 inspect，按职责与已有工具选择节点。已提供 SKILL.md 的文本附件直接传 skill_attachment_id；"
        "已有技能可用 skills 查名称和工具依赖，再传 skill_name。工具不匹配时选择合适的现有节点；"
        "在新草稿上用已知失败用例复核行为，然后才能说明效果。"
        "工作流定义决定分工、派发关系和验收规则；运行实例接收具体目标、输入和验收对象并由 worker 交付应用。"
        "通用能力缺口属于原语或工具。检查每个上级能派的完整交付物：一种结果只留一个负责人，"
        "将重复的派发入口合并，诊断与测量工具挂给该负责人。独立子项可复用同一模板并行。"
        "大型跨领域工作流的主控直接派发领域统筹；前后端各有负责人，专业实施和审查放在所属统筹下面。"
        "给 worker 指明动作、开工依赖、交付路径和通过条件。文件交付声明 required_outputs，"
        "用 required_inputs 锁定依赖版本。独立验收 worker 使用工作流固定的参数并提交检查回执。"
        "整合用 required_check_receipt 核对声明与候选版本和哈希，回执不匹配先回修复验。"
        "前端检查可复用为独立 worker，按真实交互验收，动效固定时点取样拼图并留存证据。"
        "任务要求只看屏幕时，用隔离窗口、截图和操作记录作为观察依据。"
        "个人 Dot 可以用 workflow_id 指定现有定义或草稿，用 create 从目标创建独立草稿；"
        "草稿保存后处于停用状态，明确要求启用或运行时用 enable，接着用该版本 ID 派工。"
        "已启动的运行继续使用原定义快照。"
        "工具返回草稿 ID、差异和配置校验结果。回复中说明实际执行过的检查和待验证项，"
        "配置校验通过不能当作工作流已经运行或通过验收。"
    ),
    params={
        "action": "inspect 查看定义；skills 查看技能；draft 保存节点修改。个人 Dot 另可 create 创建草稿、enable 启用草稿。",
        "workflow_id": "个人 Dot 使用目录中的目标 ID；create 时指定一个新的英文 ID。",
        "name": "create 时的工作流显示名称。",
        "requirement": "create 时提供用户最终确定的目标和验收要求。",
        "preset": "create 的脚手架：starter 或 delivery，默认 starter。",
        "node": "已有的 worker 模板名。inspect 省略本项查看整份定义的拓扑；draft 必填。",
        "base_digest": "draft 时传当前节点 inspect 返回的 baseDigest。",
        "raw": "修改配置时传变更后的完整原始节点 JSON，沿用其他字段。只改提示词时省略。",
        "role_text": "修改提示词时传完整的新提示词文本。",
        "skill_name": "给目标节点追加已知技能。与 skill_attachment_id 二选一；无需重写 raw。",
        "skill_attachment_id": "本会话当前或更早用户消息所附 SKILL.md 文本的附件 ID。",
    },
)
def edit_workflow(
    action: str, node: str | None = None, base_digest: str | None = None,
    raw: dict | None = None, role_text: str | None = None,
    skill_name: str | None = None, skill_attachment_id: str | None = None,
    workflow_id: str | None = None, name: str | None = None,
    requirement: str | None = None, preset: str | None = None,
) -> str:
    selected = _selection.get()
    if selected is None:
        raise ValueError("工作流编辑器缺少会话上下文。")
    can_manage = selected.library is not None
    if not can_manage and (workflow_id is not None or action in ("create", "enable")):
        raise ValueError("仅个人 Dot 能管理工作流目录。此会话可编辑已选择的定义。")
    if action != "create" and any(v is not None for v in (name, requirement, preset)):
        raise ValueError("name、requirement、preset 仅用于 create。")
    if action in ("create", "enable") and any(v is not None for v in (
        node, base_digest, raw, role_text, skill_name, skill_attachment_id,
    )):
        raise ValueError("创建或启用工作流时不能同时提交节点改动。")
    catalog = selected.catalog
    if action == "create":
        if not isinstance(requirement, str) or not requirement.strip():
            raise ValueError("创建工作流需要明确的 requirement。")
        item = catalog.create_draft(workflow_id, name, preset or "starter", selected.library,
                                    requirement=requirement)
        return json.dumps({key: item[key] for key in ("id", "name", "version", "enabled")}, ensure_ascii=False)
    if action == "enable" and not workflow_id:
        raise ValueError("启用需要明确的 workflow_id；使用 create 或 draft 返回的 id。")
    if not workflow_id and not selected.workflow_id:
        if can_manage:
            raise ValueError("请用 dot_projects 的 inventory 查找 workflow_id，或使用刚保存的草稿 id。")
        raise ValueError("请在普通会话顶部先选择要查看或编辑的工作流。")
    workflow_id = workflow_id or selected.workflow_id
    item = catalog.get(workflow_id)
    if not item or (not item["enabled"] and not can_manage):
        raise ValueError("会话选中的工作流不存在或已停用。")
    if action == "enable":
        load_definition(Path(item["path"]) / "workflow.json")
        saved = catalog.set_enabled(workflow_id, True)
        return json.dumps({**{key: saved[key] for key in ("id", "name", "version", "enabled")},
                           "validation": "configuration-passed"}, ensure_ascii=False)
    if node is not None and (not isinstance(node, str) or not node):
        raise ValueError("node 必须是已有的 worker 模板名。")

    if action in ("inspect", "skills") and any(value is not None for value in (
        base_digest, raw, role_text, skill_name, skill_attachment_id,
    )):
        raise ValueError("查看工作流时不能同时提交草稿改动。")
    if action == "skills":
        if node is not None:
            raise ValueError("查看技能目录只需 action。")
        result = {"availableSkills": [
            {"name": skill.name, "description": skill.description, "requiredTools": list(skill.required_tools)}
            for skill in available_skills(Path(item["path"])).values()
        ]}
    elif action == "inspect":
        if node is None:
            summaries = workflow_templates([item])
            if not summaries:
                raise ValueError("工作流定义暂时无法读取。")
            result = summaries[0]
        else:
            result = {"workflowId": workflow_id, **workflow_worker_detail(item, node)}
    elif action == "draft":
        mounting = skill_name is not None or skill_attachment_id is not None
        if not node or not base_digest or (raw is None and role_text is None and not mounting):
            raise ValueError("保存草稿需要 node、base_digest 和本次改动。")
        if mounting and (raw is not None or role_text is not None
                         or (skill_name is not None and skill_attachment_id is not None)):
            raise ValueError("挂载技能时只需选择一个技能名称或文本附件。")
        manifest = None
        if skill_attachment_id is not None:
            if not isinstance(skill_attachment_id, str) or skill_attachment_id not in selected.text_attachments:
                raise ValueError("请选择本会话截至本轮的用户文本附件。")
            manifest = selected.text_attachments[skill_attachment_id]
        payload = {
            "baseDigest": base_digest,
            "raw": workflow_worker_detail(item, node)["raw"] if raw is None else raw,
        }
        if role_text is not None:
            payload["roleText"] = role_text
        result = revise_workflow_node(catalog, item, node, payload, skill_name=skill_name, skill_manifest=manifest)
    else:
        raise ValueError("无效的工作流编辑操作。")
    return json.dumps(result, ensure_ascii=False)


def bind_workflow_editor(catalog: WorkflowRegistry, workflow_id: str | None, history: list[dict] | None = None,
                         *, library: Path | None = None) -> ExternalTools:
    """Carry authorized session context through the runtime scheduler to each call."""
    attachments = {
        key: attachment["text"] for key, (_, attachment) in task_source_attachments(history or []).items()
        if attachment["kind"] == "text" and isinstance(attachment.get("text"), str)
    }
    return bind_tool_context(edit_workflow.__name__, _selection, _WorkflowSelection(catalog, workflow_id, attachments, library))
