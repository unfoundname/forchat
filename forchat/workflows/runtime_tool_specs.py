"""Tool schema assembly, kept separate from tool execution."""
from __future__ import annotations

import copy

from ..check_specs import NODE_CHECK_HINT
from ..primitives.check_receipt import check_scope_cases, effective_check_scope
from ..primitives.program_syntax import program_spec
from ..primitives.runtime_tool_pipeline import program_tools
from ..primitives.types import WorkerInstance
from .candidate_verification import verification_leaf
from .command_scope import scoped_command_spec
from .definition import WorkerTemplate
from .delivery.delivery_commands import OFFER_SCHEMA, can_offer_commands, delivery_command_spec
from .delivery.entry_command_plan import entry_command_spec, owns_entry_command_plan
from .delivery.runtime_project_commands import (
    local_shell,
    project_command_spec,
    project_commands_open,
)
from .dispatch_paths import checkpoint_spec
from .model_tools import model_specs
from .runtime_dispatch_specs import DISPATCH_PROPERTIES, specialize_dispatch
from .runtime_host import WorkflowHost
from .runtime_specs import TOOL_SPECS, effective_tool_names
from .slice_check_scope import add_check_targets, slice_check_plan_spec
from .slice_merge import supports_merge
from .workflow_gates import (
    can_bootstrap_check_scope,
    can_dispatch_commit,
    deferred_acceptance,
    development_checks,
    file_write_operations,
    manages_project_commands,
)


class ToolSpecsMixin(WorkflowHost):
    def _request_tools(self, tpl: WorkerTemplate, worker: WorkerInstance) -> list[dict]:
        if worker.published_tools is None:
            worker.published_tools = copy.deepcopy(self._tool_specs(tpl, worker))
        return worker.published_tools

    def _tool_specs(self, tpl: WorkerTemplate, worker: WorkerInstance | None = None) -> list[dict]:
        """Project the full role once. Only birth-time grants affect the interface."""
        cache = self.__dict__.setdefault("_tool_spec_cache", {})
        workflow = getattr(self, "wf", None)
        providers = getattr(self, "providers", None)
        grants = providers.for_worker(workflow.name, tpl.name).tools if providers and workflow else None
        binding = getattr(worker, "dispatch_preflight", None) or {}
        deferred = deferred_acceptance(workflow)
        coordinated = tpl.coordination_only or bool(workflow and workflow.workers[workflow.entry].coordination_only)
        offer_commands = coordinated and can_offer_commands(self, worker)
        has_slice_checkout = bool(getattr(self, "worktree_factory", None) and binding.get("slice_checkout"))
        can_handoff = bool(not coordinated and getattr(self, "worktree_factory", None) and getattr(worker, "parent_id", None)
                           and file_write_operations(tpl.tools, require_check_receipt=tpl.require_check_receipt))
        dispatch = (bool(tpl.can_spawn) and not verification_leaf(worker)
                    and getattr(worker, "depth", 0) < getattr(self, "max_depth", 100))
        browser = not binding.get("preparation_only")
        can_merge = "wait_workers" in tpl.tools and supports_merge(self, worker, tpl)
        open_commands = project_commands_open(self)
        entry_commands = owns_entry_command_plan(tpl, worker)
        bootstrap_checks = can_bootstrap_check_scope(tpl) and (
            tpl.dispatch_acceptance == "requirement" or has_slice_checkout)
        scoped_checks = not bootstrap_checks and effective_check_scope(worker, tpl) is not None
        # Only immutable assignments may specialize a schema. Live plans, command
        # offers and acceptance names are validated on the server and sent as data.
        variable_cases = deferred or bootstrap_checks or tpl.dispatch_acceptance == "commands"
        state_names = () if variable_cases else tuple(c["name"] for c in check_scope_cases(binding))
        declared_outputs = bool(binding.get("report_required_outputs"))
        image_names = () if variable_cases else tuple(
            c["name"] for c in binding.get("acceptance_cases", []) if c.get("required_image"))
        can_integrate = development_checks(workflow, tpl) and not verification_leaf(worker)
        cache_key = (tpl.name, grants, scoped_checks, can_merge, state_names, image_names, can_handoff, can_integrate,
                     has_slice_checkout, open_commands, entry_commands, bootstrap_checks, offer_commands,
                     dispatch, browser, declared_outputs)
        if cache_key in cache:
            return cache[cache_key]
        specs: list[dict] = []
        # The template inspector can request a schema without a live Runtime.
        for name in effective_tool_names(tpl.tools, explicit_tools=tpl.explicit_tools,
                                         external=getattr(self, "external", {})):
            if name == "spawn" and "spawn_batch" in tpl.tools:
                continue
            if name in ("spawn", "spawn_batch") and not dispatch:
                continue
            if name in ("spawn", "spawn_batch"):
                spec = copy.deepcopy(TOOL_SPECS[name])
                function = spec["function"]
                child_schema = function["parameters"]
                if name == "spawn_batch":
                    children = child_schema["properties"]["children"]
                    children["description"] = "每项独立填写 template、task 和对应模板的开工条件。"
                    child_schema = children["items"]
                reviewer = self.wf.workers.get(tpl.required_review) if tpl.required_review else None
                inherited_reviewer = reviewer if (scoped_checks or bootstrap_checks) and reviewer and reviewer.dispatch_acceptance == "review" else None
                children = [self.wf.workers[child] for child in tpl.can_spawn]
                specialize_dispatch(child_schema, children, inherited_reviewer,
                                    parent=tpl, batch=function["parameters"] if name=="spawn_batch" else None,
                                    coordinated=coordinated, deferred=deferred)
                if routes := getattr(self, "worker_models", None):
                    child_schema["properties"]["model"] = {
                        "type": "string", "enum": list(routes.routes),
                        "description": "只为本次新建的子 Worker 覆盖模型。省略时按模板分配，续派沿用原模型。"}
                if name == "spawn_batch" and deferred and can_dispatch_commit(tpl):
                    function["parameters"]["properties"]["from_commit"] = {
                        "type":"string", "description":"仅本批确需上游代码时填 wait 通知的精确中间提交。"
                        "每项独立从此版本开工。按契约和夹具开工时省略。"}
                if inherited_reviewer:
                    function["description"] += (f" 派直属独验 {inherited_reviewer.name} 时，传 template 和 task；"
                                                "宿主继承当前冻结范围和状态。补充场景写在 task。")
                specs.append(spec)
            elif name == "send_worker" and deferred:
                spec = copy.deepcopy(TOOL_SPECS[name])
                spec["function"]["parameters"]["properties"].pop("check_revision", None)
                specs.append(spec)
            elif name == "wait_workers" and can_merge:
                spec = copy.deepcopy(TOOL_SPECS[name])
                spec["function"]["parameters"]["properties"]["merge"] = {
                    "type": "boolean",
                    "description": "显式传 true 时，将已结束直属实现子项本轮 PASS 的精确提交依次合入本工作树。"
                                   "冲突或未签收时保留原状并指出负责人。省略只等待。合入后需复验。"}
                specs.append(spec)
            elif name == "report":
                spec = copy.deepcopy(TOOL_SPECS["report"])
                function = spec["function"]
                parameters = function["parameters"]
                props = parameters["properties"]
                if offer_commands:
                    props["delivery_commands"] = OFFER_SCHEMA
                if can_integrate:
                    props["integration_required"] = {
                        "type": "object", "additionalProperties": {"type": "string", "minLength": 1},
                        "description": "本树通过后交接真实联调。键为主需求验收项原名，值写夹具替代了什么以及合并后的实测入口与预期。"
                                       "同名非图像项须由本树通过的检查或 covers 覆盖，真实联调状态保留 unverified。不可转交本地失败。",
                    }
                if state_names or variable_cases:
                    result_schema = {"type": "object", "required": ["status", "observation"], "additionalProperties": False,
                                     "properties": {"status": {"enum": ["passed", "failed", "unverified"]},
                                                    "observation": {"type": "string", "minLength": 1}}}
                    props["case_results"] = {
                        "type": "object", "description": "PASS 按当前已绑定的验收项原名逐项报告。额外场景放 evidence。",
                        "additionalProperties": result_schema,
                    }
                    if state_names:
                        props["case_results"].update(required=list(state_names), additionalProperties=False,
                                                     properties=dict.fromkeys(state_names, result_schema))
                if tpl.self_repair:
                    function["description"] = (
                        "提交本轮工作进展或最终交付。PASS 须符合验收要求。可修复的 FAIL 会返回原实例继续工作。"
                        "有派发清单时省略 artifacts，证据位置放 evidence。"
                        "已证实当前授权和环境下无法继续时，填写 unresolved 和 blocker，等待宿主核验。"
                    )
                    props["verdict"]["description"] = "完成填 PASS。可继续时修复并复验，确实受阻或独验发现缺陷填 FAIL。"
                    props["blocker"] = {
                        "type": "object", "additionalProperties": False,
                        "description": "所有剩余必验项都依赖此阻塞且其余工作已完成时填写。保留各未决项、具体证据和恢复条件。",
                        "properties": {
                            "reason": {"type": "string", "minLength": 1, "description": "为何原实例当前无法继续"},
                            "evidence_quote": {"type": "string", "minLength": 4,
                                               "description": "从当前任务、控制方指令或本轮工具回执中逐字摘录具体阻塞条件，"
                                                              "至少四个汉字、字母或数字。仅引用 PASS/FAIL 或目标名无法说明受阻原因。"},
                            "resume_when": {"type": "string", "minLength": 1, "description": "具备什么具体条件可恢复"},
                        },
                        "required": ["reason", "evidence_quote", "resume_when"],
                    }
                if not (scoped_checks or bootstrap_checks):
                    props.pop("include_check_receipt")
                if not has_slice_checkout:
                    props.pop("source_commit")
                elif deferred:
                    props["artifacts"]["description"] = (
                        "产品文件按当前工作树相对路径列出。原版本只读复验时，交回脚本放 .evidence/，"
                        "必须亲自在 run_checks 执行并列入 candidate_files。临时脚本与截图不提交 Git，不用强制添加。")
                else:
                    props["artifacts"]["description"] = (
                        "可省略，宿主核对派单产物。也可列本工作树中已提交且相对派工基准确有变化的额外文件。"
                        "截图或临时日志以正式回执位置放在 evidence。"
                    )
                if not can_handoff:
                    props.pop("review_commit")
                else:
                    props["review_commit"]["description"] += (
                        " 普通最终报告省略此字段，宿主会记录实际交付提交。"
                        "已完成独验或仍有 unresolved 时也省略。"
                    )
                required = parameters["required"]
                full_report = [{"required": required}]
                if state_names:
                    function["description"] += " PASS 必填 case_results，逐项报告全部冻结状态。FAIL 可省略。"
                    full_report = [
                        {"properties": {"verdict": {"enum": ["PASS"]}}, "required": [*required, "case_results"]},
                        {"properties": {"verdict": {"enum": ["FAIL"]}}, "required": required},
                    ]
                if deferred:
                    function["description"] = (
                        "首次给 verdict 和 summary。申请 PASS 时逐项给出 case_results。缺少证据时先保存并返回待补清单，"
                        "可以继续工作并只提交缺失字段，或传 {} 复核。FAIL 可直接交回阻塞情况。"
                        "每项写一句观察，长报告用相对路径引用。把影响原始需求的缺口列入 unresolved。")
                    if tpl.self_repair and tpl.coordination_only:
                        function["description"] += ("开发模式独验未过时继续派修，可修缺陷不结束任务。"
                                                    "确实无法继续时给出 blocker。只读复验按事实结束。")
                    if tpl.coordination_only or tpl.dispatch_acceptance == "review":
                        props["unresolved"]["description"] = (
                            "未完成的用户要求或缺失证据，须报 FAIL。"
                            "PASS 时只能为空。已实现且明确免测的环境写入 evidence，附实现和验证依据。")
                    parameters["required"] = []
                elif has_slice_checkout or can_handoff or declared_outputs:
                    function["description"] += " 仅纠正已有报告的产物路径时，可只传 artifacts。"
                    parameters.pop("required")
                    parameters["oneOf"] = [{"required": ["artifacts"], "maxProperties": 1}, *full_report]
                elif state_names:
                    parameters["oneOf"] = full_report
                specs.append(spec)
            elif name in TOOL_SPECS:
                specs.append(TOOL_SPECS[name])
            elif name in self.external:
                spec = self.external[name][0]
                if name == "page_interact" and image_names:
                    spec = copy.deepcopy(spec)
                    fields = spec["function"]["parameters"]["properties"]
                    if "checkpoints" in fields:
                        fields["checkpoints"] = checkpoint_spec(image_names)
                if name == "bash":
                    if local_shell(self):
                        spec = project_command_spec(spec)
                        if entry_commands:
                            params = spec["function"]["parameters"]
                            params["properties"]["acceptance_cases"] = (
                                entry_command_spec()["function"]["parameters"]["properties"]["acceptance_cases"])
                            params.pop("required", None)
                            params["oneOf"] = [{"required":["acceptance_cases"], "maxProperties":1},
                                               {"required":["command"]}]
                    elif tpl.coordination_only:
                        spec = delivery_command_spec(managed=manages_project_commands(self.wf))
                    elif entry_commands:
                        spec = entry_command_spec()
                    elif open_commands:
                        spec = project_command_spec(spec)
                    elif tpl.dispatch_acceptance == "commands" or tpl.command_scope:
                        spec = scoped_command_spec(tpl.command_scope or ())
                    if ((local_shell(self) or not (tpl.coordination_only or entry_commands or tpl.dispatch_acceptance == "commands" or tpl.command_scope))
                            and "command" in spec["function"].get("parameters", {}).get("properties", {})):
                        spec = copy.deepcopy(spec)
                        fields = spec["function"]["parameters"]["properties"]
                        planned = DISPATCH_PROPERTIES["acceptance_cases"]["items"]["properties"]
                        fields["expected_exit"] = {**planned["expected_exit"], "description":
                            "默认 0。故意给错误输入时，单独运行这一条，预先填非零退出码和 expected_diagnostic。"}
                        fields["expected_diagnostic"] = {**planned["expected_diagnostic"], "description":
                            "负测必须实际输出的报错原文片段。退出码和报错均匹配才算成功。"}
                if name == "run_checks":
                    spec = copy.deepcopy(spec)
                    function = spec["function"]
                    if development_checks(workflow, tpl):
                        params = copy.deepcopy(DISPATCH_PROPERTIES["check_scope"])
                        params.pop("description", None)
                        params["required"] = []
                        checks = params["properties"]["checks"]
                        checks["description"] = "本树可直接执行 Python 和 Node 检查。" + NODE_CHECK_HINT
                        add_check_targets(checks)
                        checks["items"]["properties"]["on_merge"] = {
                            "oneOf":[{"type":"array","items":{"type":"string"},"maxItems":64},
                                     {"type":"boolean","enum":[False]}],
                            "description":"关键行为的已提交只读检查，列额外文件或已提交目录。依赖发布物时列出包文件，无依赖填 []。多目标用 covers 标明原名。未填写时，纯类型检查和带 covers 的指定测试文件可作整合诊断。有副作用或仅限本树时填 false。"
                        }
                        function.update(description="在本工作树内自测。提交 PASS 前亲自调用本工具，bash 退出码不能代替回执。"
                                        "无需先提交 Git。脚本和候选填本树相对路径，传 {} 重跑。"
                                        "candidate_files 只填检查前已存在且检查期间不变的文件，首次构建不要填待生成的输出。",
                                        parameters=params)
                    elif bootstrap_checks:
                        function.update(slice_check_plan_spec(
                            inherited=tpl.require_acceptance_plan, allow_additions=tpl.require_acceptance_plan,
                            grouped=tpl.defer_acceptance))
                        params = function["parameters"]
                        params["required"] = []
                        function["description"] += " 首次用 check_scope 绑定，之后用 {} 重跑已绑定的范围。"
                        if tpl.defer_acceptance:
                            function["description"] += " 未冻结时可分批交已提交的预检入口，同一提交覆盖齐全后整组重跑。"
                            fields = params["properties"]
                            checks = fields["check_scope"]["properties"]["checks"]
                            checks["description"] += " 使用派工回执中的验收原名，覆盖非图像目标。" + NODE_CHECK_HINT
                            fields["check_revision"] = {
                                "type": "string", "description": "合入修复后可指定当前完整提交复验。只读复验时传 {}。"}
                            for key in ("candidate_files", "baseline_files", "timeout_seconds"):
                                fields[key] = fields["check_scope"]["properties"][key]
                    elif scoped_checks:
                        function.update(
                            description="按宿主固定的验收参数执行检查，直接调用，无需参数。",
                            parameters={"type": "object", "properties": {}, "additionalProperties": False},
                        )
                    elif checks := function.get("parameters", {}).get("properties", {}).get("checks"):
                        function["parameters"]["additionalProperties"] = False
                        checks.update(minItems=1, items=DISPATCH_PROPERTIES["required_checks"]["items"])
                    if not deferred and not bootstrap_checks and tpl.can_spawn and self.worktree_factory and not tpl.require_acceptance_plan:
                        parameters = function.setdefault("parameters", {})
                        parameters.setdefault("type", "object")
                        parameters.setdefault("properties", {})["slice_exclusions"] = {
                            "type": "array", "description": "明确排除本候选不采用的切片提交。工程统筹退役已失败的辅助 Workbench 时，用 superseded_by 引用在同一候选通过的原 owner:build。",
                            "items": {"type": "object", "required": ["owner", "head", "target", "reason"],
                                      "properties": {k: {"type": "string", "minLength": 1}
                                                     for k in ("owner", "head", "target", "reason", "superseded_by")}}}
                specs.append(spec)
        selected = model_specs(specs, tpl, deferred=deferred, dispatch=dispatch, browser=browser)
        if grants is not None:
            selected = [item for item in selected if item["function"]["name"] in grants]
        names = [item["function"]["name"] for item in selected]
        if "run_code" in names:
            readable = program_tools(self.external, tpl, names)
            selected = [item for item in selected if item["function"]["name"] != "run_code"]
            if readable:
                selected.append(program_spec(readable))
        cache[cache_key] = selected
        return cache[cache_key]
