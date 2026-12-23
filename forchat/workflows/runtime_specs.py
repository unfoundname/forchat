"""运行时工具声明（OpenAI function schema），与执行逻辑分离。"""
from __future__ import annotations

from ..primitives.context_ranges import COMPRESS_SPEC
from ..primitives.program_syntax import PROGRAM_SPEC
from ..primitives.report_read import PAGE_FIELDS
from ..tool_aliases import current_tool_names
from .board_specs import BOARD_SPEC
from .runtime_dispatch_specs import (
    DISPATCH_PROPERTIES,
    PINNED_FILE,
    WAIT_SPEC,
    WORKBENCH_COMMAND_PLAN,
)
from .workflow_gates import bound_tools


def effective_tool_names(tools: list[str], *, explicit_tools: bool = False, external=None) -> list[str]:
    """Return the single authorized model-facing interface, preserving template order."""
    names = current_tool_names(tools)
    if "rename" in names and "update_worker_status" in names:
        names.remove("update_worker_status")
    inferred = ("send_worker",) if "rename" in names else ("send_worker", "update_worker_status")
    for name in (() if explicit_tools else inferred):
        if name not in names:
            names.append(name)
    if "compress" not in names:
        names.append("compress")
    return bound_tools(names, external) if external is not None else names


TOOL_SPECS: dict[str, dict] = {
    "compress": COMPRESS_SPEC,
    "board": BOARD_SPEC,
    "run_code": PROGRAM_SPEC,
    "rename": {
        "type": "function",
        "function": {
            "name": "rename",
            "description": "为自己的当前任务设置简短的显示名称，可和业务工具同批调用。",
            "parameters": {"type": "object", "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 60}},
                           "required": ["name"], "additionalProperties": False},
        },
    },
    "update_worker_status": {
        "type": "function",
        "function": {
            "name": "update_worker_status",
            "description": "为当前交付自命名，并说明正在做的具体动作。可和业务工具同批调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "maxLength": 60},
                    "action": {"type": "string", "maxLength": 160},
                },
                "required": ["name", "action"],
                "additionalProperties": False,
            },
        },
    },
    "spawn": {
        "type": "function",
        "function": {
            "name": "spawn",
            "description": "派一个子 worker 执行子任务。只能派 can_spawn 里允许的模板。",
            "parameters": {
                "type": "object",
                "properties": {
                    **DISPATCH_PROPERTIES,
                    "wait": {"type": "boolean", "description": "是否等它跑完再继续；默认 false（异步），只有确实有依赖时才用 true"},
                },
                "required": ["template", "task"],
            },
        },
    },
    "spawn_batch": {
        "type": "function",
        "function": {
            "name": "spawn_batch",
            "description": "一次派发多个子 worker（批量），保证 manager 真正 fan-out；children 里每项字段同 spawn。",
            "parameters": {
                "type": "object",
                "properties": {
                    "children": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": DISPATCH_PROPERTIES,
                            "required": ["template", "task"],
                        },
                    },
                    "manifest": {**PINNED_FILE,
                                 "description": "已冻结的派发计划文件。内容为和 children 相同的 JSON 数组。只填 manifest 或 children。"},
                    "wait": {"type": "boolean", "description": "是否等全部完成；默认 false"},
                },
                "oneOf": [{"required": ["children"]}, {"required": ["manifest"]}],
            },
        },
    },
    "report": {
        "type": "function",
        "function": {
            "name": "report",
            "description": "提交本次工作的结构化自报交付物。这是唯一的完成信号；"
                           "字段直接放在参数对象中。PASS 须满足本轮检查和要求的独立复核。"
                           "确实受阻或独验发现阻断缺陷时提交 FAIL，原因写入 unresolved。"
                           "有派发清单时省略 artifacts 即可；截图、临时日志和命令结果放 evidence。"
                           "check_scope 在派发时指定。",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "minLength": 1, "pattern": "\\S"},
                    "source_commit": {"type": "string", "pattern": "^[0-9a-f]{7,64}$",
                                      "description": "可选。提交你预期的本轮 Git HEAD 供宿主核对。宿主只在 PASS 时签发 source_commit；未通过时实际提交保留在 slice_revision。"},
                    "review_commit": {"type":"string","description":"实现已提交，唯一待办是独立验收时，填写自己本轮修改的 Git 提交，verdict=PASS 表示开发已交接。仍有实现失败时不得填写。"},
                    "verdict": {
                        "type": "string",
                        "enum": ["PASS", "FAIL"],
                        "description": "必须显式自报 PASS/FAIL。PASS 表示自报完成，不等于已独立验收；"
                                       "FAIL 保留报告并记为未成功交付。",
                    },
                    "artifacts": {"type": "array", "items": {"type": "string", "minLength": 1}},
                    "decisions": {"type": "array", "items": {"type": "string"}},
                    "unresolved": {"type": "array", "items": {"type": "string"}},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                    "include_check_receipt": {"type": "boolean",
                                              "description": "可选。设为 true 时由宿主附上本轮仍有效的 check_scope 通过回执。"
                                                             "有阻塞的 FAIL 也可附已通过部分的回执。"},
                    "contracts_used": {
                        "type": "object",
                        "description": "仅填写实际采用的已注册契约 ID 和版本。没有则省略；"
                                       "以宿主交付的契约或 read_contracts 的当前记录为准。",
                        "additionalProperties": {"type": "integer", "minimum": 1},
                    },
                },
                "required": ["summary", "verdict"],
                "additionalProperties": False,
            },
        },
    },
    "read_state": {
        "type": "function",
        "function": {
            "name": "read_state",
            "description": "读取当前 worker 自己的 plan 与私有笔记。key=plan 只读 plan，key=<笔记名> 读单条。",
            "parameters": {
                "type": "object",
                "properties": {"key": {"type": "string"}},
            },
        },
    },
    "write_note": {
        "type": "function",
        "function": {
            "name": "write_note",
            "description": "写一条本 worker 私有笔记（其他 worker 看不到）。用于防止上下文遗忘；"
                           "需要跨 worker 共享请用契约/facts/任务描述。",
            "parameters": {
                "type": "object",
                "properties": {"key": {"type": "string"}, "value": {"type": "string"}},
                "required": ["key", "value"],
            },
        },
    },
    "write_plan": {
        "type": "function",
        "function": {
            "name": "write_plan",
            "description": "写当前 worker 自己的执行计划（私有，会注入自己的系统提示）。"
                           "带 revision；传 expected_revision 可防止旧计划覆盖新计划。",
            "parameters": {
                "type": "object",
                "properties": {
                    "goal": {"type": "string"},
                    "steps": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "步骤数组，例如 [{\"text\":\"读契约\",\"status\":\"done\"}]",
                    },
                    "open_questions": {"type": "array", "items": {"type": "string"}},
                    "status": {"type": "string", "description": "active / done / blocked"},
                    "expected_revision": {"type": "integer"},
                },
                "required": ["steps"],
            },
        },
    },
    "read_plan": {
        "type": "function",
        "function": {
            "name": "read_plan",
            "description": "读取当前 worker 自己的 plan（含 revision）。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    "read_worker_plan": {
        "type": "function",
        "function": {
            "name": "read_worker_plan",
            "description": "读取指定 worker 的 plan（只读，用于父 worker 检查子任务进度）。可传完整 ID 或唯一编号。",
            "parameters": {
                "type": "object",
                "properties": {"worker_id": {"type": "string"}},
                "required": ["worker_id"],
            },
        },
    },
    "read_plan_history": {
        "type": "function",
        "function": {
            "name": "read_plan_history",
            "description": "读取某 worker 的 plan revision 历史（默认自己），用于回看为什么改路线。可传完整 ID 或唯一编号。",
            "parameters": {
                "type": "object",
                "properties": {"worker_id": {"type": "string"}},
            },
        },
    },
    "write_delivery_manifest": {
        "type": "function",
        "function": {
            "name": "write_delivery_manifest",
            "description": "从当前整合任务的宿主验收回执写入交付清单。宿主填写基准和文件哈希，"
                           "只需提供派发时声明的相对输出路径。",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "交付清单路径，例如 delivery.json"}},
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
    "write_artifact": {
        "type": "function",
        "function": {
            "name": "write_artifact",
            "description": "把交付附件写进本次运行目录，返回可直接填入 report.artifacts 的运行目录相对路径。",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "附件名，例如 patch.diff"},
                    "content": {"type": "string", "description": "附件内容"},
                },
                "required": ["name", "content"],
            },
        },
    },
    "read_worker_report": {
        "type": "function",
        "function": {
            "name": "read_worker_report",
            "description": "读取 Worker 当前交付的报告和有效验收回执。长报告的 pages 按字段给出条数和首次请求。"
                           "将 next 作为本工具参数继续读取直到 null；entries 按 index、start 顺序给出原文。",
            "parameters": {
                "type": "object",
                "properties": {
                    "worker_id": {"type": "string", "description": "完整实例 ID，或本次运行中唯一的编号，如 n018。报告返回完整 ID。"},
                    "field": {"type": "string", "enum": list(PAGE_FIELDS),
                              "description": "分页读取未解决项、证据或阶段回执。按条目拼接阶段回执 text 后得到"
                                             " {name, receipt} JSON。省略时返回报告概览。"},
                    "delivery": {"type": "integer", "minimum": 1, "description": "绑定读取的交付轮次。"},
                    "offset": {"type": "integer", "minimum": 0, "description": "next 提供的条目索引。"},
                    "char_offset": {"type": "integer", "minimum": 0, "description": "next 提供的条目内字符位置。"},
                },
                "required": ["worker_id"],
            },
        },
    },
    "inspect_worker": {
        "type": "function",
        "function": {
            "name": "inspect_worker",
            "description": "视察一个在跑/卡住的 worker：返回任务、状态、预算、是否 suspect、最近事件。"
                           "只读，不重启也不停止；父 agent 用它判断子 agent 是否真的偏离工作。",
            "parameters": {
                "type": "object",
                "properties": {
                    "worker_id": {"type": "string", "description": "要视察的 worker id"},
                    "tail": {"type": "integer", "description": "返回最近多少条事件，默认 8"},
                },
                "required": ["worker_id"],
            },
        },
    },
    "wait_workers": WAIT_SPEC,
    "stop_worker": {
        "type": "function",
        "function": {
            "name": "stop_worker",
            "description": "请求停止一个仍在运行的 worker（协作式：它在下一个分片/下一轮边界退出）。",
            "parameters": {
                "type": "object",
                "properties": {"worker_id": {"type": "string"}},
                "required": ["worker_id"],
            },
        },
    },
    "restart": {
        "type": "function",
        "function": {
            "name": "restart",
            "description": "把**你自己**重启：清空当前对话，用同一个 worker 实例、同一模板/范围重新开始"
                           "（事实库保留）。上下文涣散、越跑越差时用它，比继续喂更划算。",
            "parameters": {
                "type": "object",
                "properties": {
                    "task": {"type": "string", "description": "重启后的任务；省略则沿用当前任务"},
                },
            },
        },
    },
    "write_fact": {
        "type": "function",
        "function": {
            "name": "write_fact",
            "description": "把一条'事实'写进**你这个 worker 自己的**事实库（落盘长期保存）。"
                           "restart/续跑之后的新 agent 会自动在系统提示里看到这些事实。",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "事实名，例如 '构建命令'"},
                    "content": {"type": "string", "description": "事实内容（尽量短、可验证）"},
                },
                "required": ["name", "content"],
            },
        },
    },
    "read_facts": {
        "type": "function",
        "function": {
            "name": "read_facts",
            "description": "读事实：默认读自己的；也可以读别的 worker 的（协调时用）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "worker_id": {"type": "string", "description": "要读谁的；省略则读自己的"},
                },
            },
        },
    },
    "write_contract": {
        "type": "function",
        "function": {
            "name": "write_contract",
            "description": "写一条契约（接口签名/数据格式/命令约定），注入所有 agent 的提示词，"
                           "不会被 compact 抹掉。status=draft 表示还在演进；frozen 表示下一波依赖它；"
                           "deprecated 表示已废弃。可附带可执行 checks；模板开 require_contracts 时 "
                           "report 前必须全部 PASS。",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "契约名，例如 'GET /api/videos 响应'"},
                    "content": {"type": "string", "description": "契约内容（字段/类型/示例）"},
                    "checks": {
                        "type": "array",
                        "description": "机器校验脚本列表，格式同 run_checks："
                                       "[{name, script, args?, cwd?}]；约定只能放 .py",
                        "items": {"type": "object"},
                    },
                    "status": {
                        "type": "string",
                        "enum": ["draft", "frozen", "deprecated"],
                        "description": "默认 draft；准备让下一波并行实现时再 frozen",
                    },
                    "covers": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "这条契约覆盖的 surface id（路由/文件 glob），"
                                       "用于 report 前的覆盖检查",
                    },
                    "change_reason": {"type": "string", "description": "为什么写/改这条契约"},
                    "replace": {"type": "boolean", "description": "确实要改时传 true（会升版本）"},
                },
                "required": ["key", "content"],
            },
        },
    },
    "propose_contract_change": {
        "type": "function",
        "function": {
            "name": "propose_contract_change",
            "description": "提交契约变更请求（任何 worker 可提）：必须带完整新 content、原因和影响切片；"
                           "root 用 decide_contract_change 批准后才会升版本。",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "reason": {"type": "string"},
                    "content": {"type": "string", "description": "完整的新契约内容"},
                    "checks": {"type": "array", "items": {"type": "object"}},
                    "covers": {"type": "array", "items": {"type": "string"}},
                    "affected": {"type": "array", "items": {"type": "string"},
                                 "description": "受影响的切片/worker/文件"},
                    "status": {"type": "string", "enum": ["draft", "frozen", "deprecated"]},
                },
                "required": ["key", "reason", "content"],
            },
        },
    },
    "decide_contract_change": {
        "type": "function",
        "function": {
            "name": "decide_contract_change",
            "description": "root 专用：批准/拒绝一条契约变更；批准会升版本并更新 checks。"
                           "拒绝要写 note（原因），让提案方知道下一步。",
            "parameters": {
                "type": "object",
                "properties": {
                    "change_id": {"type": "string"},
                    "approve": {"type": "boolean"},
                    "note": {"type": "string"},
                },
                "required": ["change_id", "approve"],
            },
        },
    },
    "check_contract_coverage": {
        "type": "function",
        "function": {
            "name": "check_contract_coverage",
            "description": "检查 surface 清单（docs/surface.json）里每个路由/文件是否被某条契约的 "
                           "covers 覆盖，或列在 exceptions 里；report 前 require_coverage 会自动跑。",
            "parameters": {
                "type": "object",
                "properties": {
                    "surface_path": {"type": "string",
                                     "description": "默认 docs/surface.json"},
                },
            },
        },
    },
    "verify_contract": {
        "type": "function",
        "function": {
            "name": "verify_contract",
            "description": "机器校验冻结契约：重算内容 hash，跑契约里的 checks；返回 PASS/FAIL。",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "只校验某一条；空 = 全部"},
                },
            },
        },
    },
    "read_contracts": {
        "type": "function",
        "function": {
            "name": "read_contracts",
            "description": "按 key 读取一条契约的完整正文、版本、状态与待决变更；省略 key 时读取全部。",
            "parameters": {"type": "object", "properties": {"key": {"type": "string"}}},
        },
    },
    "send_worker": {
        "type": "function",
        "function": {
            "name": "send_worker",
            "description": "给同一 run 的 worker 发消息。直属父 worker 或 root 可唤醒 done/failed 的 worker，"
                           "沿用同一 ID 开始新一轮交付；host 同样可续派。killed 不可唤醒。"
                           "续派已结束的实例须有要执行的新任务或返修。查看其已交付结论和证据用 read_worker_report。"
                           "活跃 worker 在下一轮收到消息。已结束同级的普通消息转交共同上级，不会续派。",
            "parameters": {
                "type": "object",
                "properties": {
                    "worker_id": {"type": "string", "minLength": 1, "description": "目标 worker id"},
                    "write_paths": {"type": "array", "items": {"type": "string"},
                                    "description": "返修文件使用接收者工作树内的相对路径，也支持已带工作树前缀的路径。宿主核对原权限。"},
                    "after_delivery": {"type": "integer", "minimum": 1,
                                       "description": "按最新报告续派：填该目标已交付的 delivery。宿主只在该轮仍为最新且尚无续派时接单。给活跃目标补充消息时省略。"},
                    "check_revision": {"type": "string", "pattern": "^([0-9a-f]{40}|[0-9a-f]{64})$",
                                       "description": "直属父 Worker 在 after_delivery 续派时批准的完整 Git 提交。保留原检查、验收项和候选范围，子需求修订须与原负责人干净的 HEAD 一致。"},
                    "command_plan": WORKBENCH_COMMAND_PLAN,
                    "message": {"type": "string", "minLength": 1, "maxLength": 4000,
                               "description": "活跃目标收到澄清消息；目标已结束时这是本轮任务输入，"
                               "最多 4000 字符。续派写目标、相对原任务的差分与验收；已有长报告引用来源 Worker ID 和交付轮次。"},
                },
                "required": ["worker_id", "message"],
            },
        },
    },
}
