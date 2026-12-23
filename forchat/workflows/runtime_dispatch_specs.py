"""Fields shared by single dispatch and each item of a batch."""

from .workflow_gates import can_bootstrap_check_scope

PINNED_FILE = {
    "type": "object", "required": ["path", "sha256"], "additionalProperties": False,
    "properties": {"path": {"type": "string"},
                   "sha256": {"type": "string", "pattern": "^[0-9a-fA-F]{64}$"}},
}
_REQUIRED_INPUTS = {
    "type": "array",
    "items": {"oneOf": [{"type": "string"}, PINNED_FILE]},
    "description": "开工必需的共享工作区文件。路径字符串在派发时查可读性。{path,sha256} 在派发和首次开工时核对版本，"
                   "文件变化时须用当前版本重新交接。局部测试使用已冻结的输入夹具时，只列实际开工输入。"
                   "Heavy 主控批派先逐项预检，通过后才分配工作树。",
}
_REQUIRED_OUTPUTS = {
    "type": "array", "items": {"type": "string"},
    "description": "本任务要写入的工作区相对文件路径，按文件工具或模板声明的 command_scope.outputs 核对权限。"
                   "通过 write_artifact 交付的运行附件由该工具登记，对应路径无需列入。",
}
_REQUIRED_CHECKS = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "script": {"type": "string"},
                       "timeout_seconds": {"type":"number","exclusiveMinimum":0,
                                           "description":"仅为这一项覆盖默认检查超时，单位秒。"},
                       "parallel": {"type": "boolean", "description": "连续标 true 的独立检查并发执行，"
                                    "共享端口、数据库、构建输出或依赖上一步时省略，按序执行。"},
                       "cwd": {"type": "string"}, "args": {"type": "array", "items": {"type": "string"}}},
        "required": ["script"],
    },
    "description": "按 run_checks 格式列出本轮必须执行的检查。派发前按子 worker 实际范围核对脚本和 cwd，不运行检查或放宽权限。",
}
_CHECK_SCOPE = {
    "type": "object",
    "description": "并行共享工作区的大项目，派发需验收的切片时固定检查脚本、基准文件和候选文件。"
                   "确认脚本在子 worker 的读取范围内；模板已有完整验收声明时沿用。check_scope 由派发方填写。",
    "properties": {
        "checks": _REQUIRED_CHECKS,
        "candidate_files": {"type": "array", "items": {"type": "string"}},
        "baseline_files": {"type": "array", "items": {"type": "string"},
                           "description": "本轮检查实际读取的基准，如已冻结的输入夹具。整合检查另绑定实际依赖。"},
        "timeout_seconds": {"type": "number", "exclusiveMinimum": 0},
    },
    "required": ["checks", "candidate_files"],
    "additionalProperties": False,
}
_REQUIRED_CHECK_RECEIPT = {
    "type": "object", "additionalProperties": False,
    "description": "引用已完成 worker 的通过回执。派发时核对工作区、交付轮次、基准和完整候选，首次开工时复核工作区中的文件。",
    "properties": {
        "worker_id": {"type": "string"},
        "delivery": {"type": "integer", "minimum": 1},
        "baseline": {"type": "string"},
        "candidate_files": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    },
    "required": ["worker_id", "delivery", "baseline", "candidate_files"],
}
DISPATCH_PROPERTIES: dict[str, dict] = {
    "template": {"type": "string", "description": "worker 模板名"},
    "task": {"type": "string", "description": "交给它的完整任务描述"},
    "required_inputs": _REQUIRED_INPUTS,
    "acceptance_cases": {
        "type": "array", "minItems": 1,
        "description": "一次列出必验项。状态项 name 对应 check_scope.checks 的 name（未命名时为脚本路径），setup 写入口与触发条件，expected 写可观察结果。命令项另填 command 参数数组、inputs 前置文件、outputs 要生成的文件、after 前置项名称。专门的负测填非零 expected_exit 和精确 expected_diagnostic。",
        "items": {"type": "object", "additionalProperties": False, "required": ["name", "setup", "expected"],
                  "properties": {"timeout_seconds": {"type": "number", "minimum": 1, "maximum": 600},
                                 "required_image": {"type": "string", "description": "界面项用当前工作树 .screenshots/ 下的相对 PNG 路径，验收时实际截图并读图。"},
                                 "expected_exit": {"type": "integer", "minimum": 0, "maximum": 255},
                                 "expected_diagnostic": {"type": "string", "minLength": 1, "maxLength": 500},
                                 **{k: {"type": "string", "minLength": 1} for k in ("name", "setup", "expected")},
                                 **{k: {"type": "array", "items": {"type": "string"}} for k in ("command", "inputs", "outputs", "after", "owners")}}},
    },
    "required_reads": {"type": "array", "items": {"type": "string"},
                       "description": "开工必读的短 UTF-8 文档相对路径。宿主核对双方读取范围、固定版本，将全文交给子实例。大文件先整理入口索引。"},
    "required_outputs": _REQUIRED_OUTPUTS,
    "report_required_outputs": {
        "type": "boolean",
        "description": "首次交付的 report 工作区产物必须来自 required_outputs。PASS 需引用全部产物；部分交付可引用已有子集。",
    },
    "require_output_changes": {
        "type": "boolean",
        "description": "配合 report_required_outputs，要求每轮 PASS 的所有必需产物比本轮开工时新增或内容变更。续派仍按原产物范围核对。",
    },
    "required_checks": _REQUIRED_CHECKS,
    "required_check_receipt": _REQUIRED_CHECK_RECEIPT,
    "check_scope": _CHECK_SCOPE,
    "dedupe_key": {"type": "string", "description": "同一 key 活跃时不重复派发。持续负责的职责使用 owner: 前缀（例如 owner:build），已结束仍沿用原实例，用 send_worker 明确交付差分。"},
    "fork_context": {"type": "boolean", "description": "继承父 worker 当前对话；Git 独立工作树从派发时父级已提交的版本创建。"},
    "paths": {
        "type": "array", "items": {"type": "string"},
        "description": "工作树派单请省略此项，宿主创建切片并展开相对路径。其他模板省略时采用模板范围或继承父级。"
                       "子 worker 的范围必须位于父级授权内。",
    },
}


WORKBENCH_COMMAND_PLAN = {
    "type": "object", "additionalProperties": False,
    "required": ["source_commit", "acceptance_cases"],
    "description": "续派已结束的原 owner:build 时更换冻结命令计划。必填 after_delivery，"
                   "路径相对于接收者工作树；保留原阶段、结果和依赖。",
    "properties": {
        "source_commit": {"type": "string", "pattern": "^[a-f0-9]{40}([a-f0-9]{24})?$",
                          "description": "原负责人工作树的当前干净提交。"},
        "acceptance_cases": DISPATCH_PROPERTIES["acceptance_cases"],
    },
}


def requirement_cases_spec(description, *, references=False):
    cases = DISPATCH_PROPERTIES["acceptance_cases"]
    source = cases["items"]
    item = {**source, "properties": {k: source["properties"][k] for k in
                                     ("name", "setup", "expected", "required_image")}}
    if references:
        item = {"oneOf": [item, {"type":"string", "minLength":1}]}
    return {**cases, "items": item, "description": description}


def specialize_dispatch(dispatch, templates, inherited_reviewer, *, parent=None, batch=None, coordinated=False, deferred=False):
    """Give single requests and batch children the same model-facing rules."""
    fields = dispatch["properties"]
    names = [template.name for template in templates]
    fields["template"].update(
        enum=names,
        description="每项都必须填写 template，可选：" + "、".join(names) + "。dedupe_key 另填职责键。",
    )
    without_cases = [t.name for t in templates if not (t.dispatch_acceptance or t.coordinates_dispatch_cases)]
    if any(t.dispatch_acceptance == "requirement" for t in templates):
        fields["dedupe_key"]["description"] = "子需求在当前父级内的唯一短名，重复派发沿用原实例和验收项。"
        fields["check_scope"]["description"] = "子需求已有可执行的验收脚本时可绑定，否则由子需求首次检查时补齐。"
        if batch and parent and parent.dispatch_acceptance == "requirement":
            if coordinated:
                for key in ("paths", "required_checks", "required_check_receipt", "required_outputs",
                            "report_required_outputs", "require_output_changes"):
                    fields.pop(key)
                fields["task"]["description"] = (
                    "一项可验收的结果、负责的文件、最小样例与交给上级的检查入口。新建文件和待开发的检查写在这里。"
                    "共享代码交给一位负责人，其他人按接口自测。")
                batch["properties"]["wait"]["description"] = (
                    "默认 false。首批一次派完能按契约独立开工的需求，再用 wait_workers 收取先完成的交付。")
            if all(t.dispatch_acceptance in ("requirement", "review") for t in templates):
                fields["acceptance_cases"] = requirement_cases_spec(
                    "每个子需求给出 name、setup、expected 和可选 required_image。"
                    "与本层相同的验收项可直接写名称字符串，使用局部夹具时另写完整条目。", references=True)
            if parent.require_acceptance_plan:
                batch["properties"]["acceptance_cases"] = requirement_cases_spec(
                    "首次批派填写主需求的整合验收项。只派一个且与主需求相同时可省略，沿用该子项。后续派工省略。")
    if len(without_cases) == len(templates):
        fields.pop("acceptance_cases")
    elif without_cases:
        fields["acceptance_cases"]["description"] += " 派 " + "、".join(without_cases) + " 时省略此字段。"
    requirements = (
        ("dedupe_key", [t for t in templates if t.dispatch_acceptance == "requirement"],
         "当前父需求内稳定的短名，文字、数字、下划线或连字符，最长 80 字。"),
        ("required_outputs", [t for t in templates if t.require_candidate_output],
         "至少填一个本实例要交付的文件，同一路径也须列在 check_scope.candidate_files。"),
        ("required_reads", [t for t in templates if t.require_dispatch_reading],
         "至少填一份本任务实际使用的实现索引或契约短文。"),
        ("check_scope", [t for t in templates if t.require_dispatch_check_scope
                         and not (t.check_scope or t.check_scope_source) and t is not inherited_reviewer],
         "绑定可执行的检查与要验的候选文件。"),
        ("acceptance_cases", [t for t in templates if t.dispatch_acceptance == "requirement"
                              or t.dispatch_acceptance == "states" and not can_bootstrap_check_scope(t)],
         "每个检查名对应一个同名状态，浏览器场景编号写入 setup 或 expected。"),
    )
    for field, required_by, instruction in requirements:
        if not required_by:
            continue
        fields[field]["description"] += " 派 " + "、".join(t.name for t in required_by) + " 时必填：" + instruction
        if len(required_by) == len(templates):
            dispatch["required"].append(field)
            if fields[field]["type"] == "array":
                fields[field]["minItems"] = 1
    if inherited_reviewer:
        for field in ("check_scope", "acceptance_cases"):
            fields[field]["description"] += f" 派 {inherited_reviewer.name} 时省略此字段。"
    if coordinated and parent and parent.dispatch_acceptance == "requirement" and not any(
            t.require_dispatch_check_scope and t is not inherited_reviewer for t in templates):
        fields.pop("check_scope")
    choices = [t.name for t in templates if t.dispatch_acceptance == "requirement"]
    if deferred and batch and choices:
        dispatch["required"] = [key for key in dispatch["required"] if key not in ("template", "dedupe_key")]
        batch["properties"]["children"]["description"] = "每项需求选择合适的 template，再提供 task 和 acceptance_cases。"
        if len(templates) == 1:
            fields.pop("template")
        elif len(choices) == 1:
            fields["template"]["description"] = "实现任务省略。派独验时指定独验模板。"
        else:
            fields["template"]["description"] = (
                f"根据本层能力说明选择交付者，可多次选用同一模板。实现项省略时默认 {choices[0]}。"
                "续派原负责人用 send。")
        for key in ("dedupe_key", "required_inputs", "required_reads", "fork_context"):
            if key not in dispatch["required"]:
                fields.pop(key, None)
        fields["task"]["description"] = "描述要交付的一项需求。"
        fields["acceptance_cases"]["description"] = "只填可验证的目标。已有目标可按名称引用，无需准备脚本或文件。"
        if "acceptance_cases" in batch["properties"]:
            batch["properties"]["acceptance_cases"]["description"] = "跨项验收目标。首次省略时汇总本批各子项的目标。"


WAIT_SPEC = {
    "type": "function",
    "function": {
        "name": "wait_workers",
        "description": "等待异步派出的子 worker 完成（spawn(wait=false) 之后用它汇合）。"
                       "开工阶段可用 until=any 在一项依赖结束时返回；最终汇合用默认 all。",
        "parameters": {
            "type": "object",
            "properties": {
                "worker_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要等的 worker id 列表；省略表示全部直接子 worker",
                },
                "timeout_seconds": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "description": "默认等待 120 秒，长任务可给更久。实际等待受运行和调用 worker 的剩余时间约束。"
                                   "收到消息或满足汇合条件时提前返回；本次等待超时，子项仍继续执行。",
                },
                "until": {"type": "string", "enum": ["all", "any"],
                          "description": "all 等全部（默认）；any 等任一指定 worker 结束，含失败终态。开工前仍须核对产物。"},
                "include_receipts": {"type": "boolean", "description": "为已结束的子项返回报告已附且当前有效的候选验收回执。"},
            },
        },
    },
}
