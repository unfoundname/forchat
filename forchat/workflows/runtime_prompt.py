"""PromptMixin：构造每个 worker 的初始消息与兜底报告。"""
from __future__ import annotations

import json
from functools import lru_cache
from subprocess import SubprocessError

from ..model_actions import model_names, model_text
from ..primitives.check_receipt import effective_check_scope
from ..primitives.report_read import handoff_limitations
from ..primitives.types import Report, WorkerInstance
from ..primitives.worker_prompt_contract import WORKER_CONTRACT
from .candidate_verification import verification_leaf, verification_run
from .check_binding import needs_slice_check_scope
from .claiming import invitation
from .definition import WorkerTemplate
from .dispatch_inventory import empty_start
from .dispatch_paths import CURRENT_BRIEF, handoff_briefs
from .dispatch_plan import dispatch_preflight_view
from .integration import INTEGRATION_FORMAT, top_level_owner
from .model_tools import consider_delegation
from .runtime_host import WorkflowHost
from .runtime_updates import contract_context, saved_context
from .visual_evidence import preview_entries
from .workflow_gates import (
    bound_tools,
    deferred_acceptance,
    development_checks,
    manages_project_commands,
    uses_implementation_worktrees,
)


def _resume_owners(workers: dict[str, WorkerInstance], ids: list[str]) -> dict[str, int]:
    """Map restored branches to their top-level contacts and count the lower-level items."""
    counts: dict[str, int] = {}
    for wid in ids:
        child = workers.get(wid)
        if child is None:
            continue
        owner = top_level_owner(workers, child)
        counts[owner.id] = counts.get(owner.id, 0) + int(owner.id != wid)
    return counts


@lru_cache(maxsize=256)
def _base_system(role: str, tools: tuple[str, ...], spawn_text: str, explicit_tools: bool,
                 names: tuple[str, ...]) -> str:
    tool_names = ", ".join(names) or "无"
    if explicit_tools:
        contract = "\n".join(line for line in WORKER_CONTRACT.split("\n") if not (
            (" wait " in line and "wait_workers" not in tools)
            or (" send " in line and "send_worker" not in tools)
        ))
    else:
        contract = WORKER_CONTRACT
    spawn_hint = "需要子任务时用 dispatch。每项填在 children 数组里。\n" if spawn_text else ""
    status_hint = ("开工时用 rename 为当前交付命名，可以和首批操作一起发。\n"
                   if not explicit_tools or {"rename", "update_worker_status"}.intersection(tools) else "")
    plan_hint = "用 record(action='read') 查看自己的计划和笔记。\n"
    system = (
        f"{contract}\n"
        "--- 运行时约定 ---\n"
        f"{spawn_hint}完成时用 report 提交交付物（这是唯一的完成信号）。\n"
        + status_hint
        + (plan_hint if {"read_plan", "read_state"}.intersection(tools) else "")
        + "\n"
        f"{role}\n\n"
        f"本模板的能力：{tool_names}。工具接口固定，当前任务和可执行范围以宿主最新消息及回执为准。\n"
    )
    if "run_code" in names:
        system += ("需要批量读文件、查多处引用或筛选大段文本时，优先一次 run_code，用工具说明中的受限 Python 语法。"
                   "并发用 parallel，最后用 inspect 只输出结论和必要原文。单个文件可直接 read。"
                   "不用 run_code 调终端、改文件、派工或提交报告。\n")
    if "compress" in names:
        system += ("需要节省上下文时，可用 compress({}) 查看编号，只归纳已用完的交互。"
                   "编号清单只供参考。保留当前实现所需的原文，摘要写清已确认的接口、结论、路径和待办。\n")
    if "read_image" in tools:
        system += "图片也用 read(path=...)，参考图可加 reference=true。\n"
    if spawn_text:
        system += (
            "\n--- 可派生的 worker（dispatch 的可选模板） ---\n"
            + spawn_text
            + ("\n写明任务边界和必要输入，用 dispatch 的 wait:true 直接收结果。\n"
               if explicit_tools and "wait_workers" not in tools
               else "\n选择时想清楚：任务边界、它需要的上下文、是否要 wait=false 并行。\n")
        )
    return model_text(system)


class PromptMixin(WorkflowHost):

    def _truncation_notice(self, worker, template, *, attempt=1):
        prefix = "上一条响应被 max_tokens 截断。"
        if self.wf.workers[self.wf.entry].coordination_only:
            prefix += ("刚才没有执行任何操作。直接做最小的下一步。"
                       if attempt == 1 else "已连续两次未执行。缩小本次操作，完成后再接着做。")
            if worker.report_draft.get("reason") == "pending":
                return prefix + "只补报告待补字段，每项写一句实测结论。已有材料无需重发。"
            if template.coordination_only:
                if not (worker.dispatch_preflight or {}).get("acceptance_cases"):
                    if attempt > 1:
                        return (prefix + "立即发一次 dispatch。shared 只留必需接口、文件归属与一个样例。"
                                "每个就绪需求用一句 task，acceptance_cases 用短目标字符串，省去解释和实现细节。")
                    return (prefix + "直接 dispatch 同批派出就绪需求。shared 简列接口、共用字段、文件归属和一个样例。"
                            "children 每项一句 task，引用简短验收目标。其余局部设计由负责人完成。")
                return prefix + "核对已派发的需求与回执，只做下一步统筹动作。不要重复派单或自行实现。"
            if template.dispatch_acceptance == "review":
                return prefix + "按原验收项核对证据，简短列出结论与具体缺口，避免复述全文。"
            if consider_delegation(self, worker, template):
                return (prefix + "若几个操作共用同一实现，自己先落一个文件或一段函数，收到结果再继续。"
                        "若仍有可独立验收的需求，按能力选 template，直接用 dispatch 同批派出。"
                        + ("从最小可测试模块入手，不要在一条响应里完成全部模块。" if attempt > 1 else ""))
            return (prefix + "用 write、edit 先完成一个文件，测试和接线分轮进行。"
                    if attempt == 1 else prefix + "用 write、edit 只落一个函数或一小段差异，收到结果再补齐。")
        return prefix + "请压缩为一个完整可执行的动作，按当前工具表继续。"

    def _initial_messages(self, worker: WorkerInstance, tpl: WorkerTemplate) -> list[dict]:
        lines = []
        external = getattr(self, "external", {})
        shared = bound_tools(self.wf.shared_tools, external)
        factory = getattr(self, "worktree_factory", None)
        if worker.parent_id is None and factory and uses_implementation_worktrees(self.wf):
            lines.append(f"本轮实现工作树目录：{factory.target_root}。由宿主分配分支和各自的工作树，"
                         "最终整合在项目主工作目录完成。")
            if (tpl.coordination_only and not (worker.dispatch_preflight or {}).get("integration_base")
                    and callable(getattr(factory, "position", None))):
                try:
                    head, branch = factory.position(factory.repo)
                except (OSError, ValueError, RuntimeError, SubprocessError):
                    lines.append("启动时未能取得 Git 版本，首次派工会重新核对。")
                else:
                    lines.append(f"宿主已取得整合根启动版本 {head}，分支 {branch}。首次派工默认使用当前提交。")
                    if (manages_project_commands(self.wf) and worker.delivery == 1
                            and not verification_run(worker) and empty_start(factory)):
                        lines.append("启动时没有项目代码。需求和验收目标已随任务交接，无需探测目录或重查 Git。"
                                     "先判断哪些需求能用约定和最小夹具自测。能开工就用 dispatch.shared "
                                     "同时交接契约并派工，无需先生成应用入口。")
                    else:
                        lines.append("已有项目按需用 read(path='.') 核对入口、附件和约定，无需重查 Git。")
        leaf = verification_leaf(worker)
        names = tuple(spec["function"]["name"] for spec in self._request_tools(tpl, worker))
        can_spawn = () if leaf or verification_run(worker) or "dispatch" not in names else tpl.can_spawn
        if can_spawn and shared:
            lines.append(f"以下模板均可使用 {', '.join(model_names(shared))}。各行另列专属工具。")
        choices = [key for key in can_spawn if development_checks(self.wf, self.wf.workers[key])]
        if choices:
            selection = ("共享开发按能力填顶层 pool，children 省略 template" if "board" in tpl.tools
                         else f"按独立交付能力选 template，省略时默认 {choices[0]}")
            lines.append(f"本层实现模板，{selection}。可重复选用。"
                         "每项填 task、acceptance_cases，分别在独立工作树自测、提交。专长说明不代表实测评分。")
        for child_name in can_spawn:
            child = self.wf.workers.get(child_name)
            if child is None:
                continue
            desc = child.description or "（暂无说明）"
            inherited_review = child.dispatch_acceptance == "review" and tpl.dispatch_acceptance == "requirement"
            if inherited_review:
                desc += " 本级整合检查通过后派出，自动继承检查范围和验收项。"
            elif child_name in choices:
                skills = "（技能 " + "、".join(child.skills) + "）" if child.skills else ""
                lines.append(f"- {child_name}: {desc}{skills}")
                continue
            elif child.dispatch_acceptance:
                desc += f" 开工须交 acceptance_cases（{child.dispatch_acceptance} 模式），覆盖本轮全部必验项。"
            if child.implementation_worktree and factory:
                tree = (worker.dispatch_preflight or {}).get("slice_checkout")
                container = factory.repo / tree / ".worktrees" if tree else factory.target_root
                desc += (f" 宿主从本级 HEAD 在 {container} 创建切片；省略 paths，输入、输出、必读文件、"
                         "检查脚本和 cwd 填切片内相对路径。统筹合入前须核对原负责人当前提交。")
            if child.shared_check_script:
                desc += (f" 每页通过同一验收入口 {child.shared_check_script} 实测，"
                         "check_scope.checks 的 args 指明本页路由/场景。直属独验可省略 check_scope 和 acceptance_cases，沿用原派单。")
                if child.implementation_worktree:
                    desc += " 共享入口用 --owner 和本页 dedupe_key 选本地断言，每项 owners 只列本页；跨页路由另交统筹。"
            if child.owner_stages:
                desc += " 固定职责必验阶段及前置：" + json.dumps(child.owner_stages, ensure_ascii=False)
            if child.require_candidate_output:
                desc += " required_outputs 至少含一个本实例交付并进入 candidate_files 的实际文件。"
            if child.require_dispatch_reading:
                desc += " 开工必填 required_reads：本任务的生产入口/实现索引或契约短文。"
            if child.require_dispatch_check_scope and not (inherited_review or child.check_scope or child.check_scope_source):
                desc += " 派发时必须绑定 check_scope（可读取的 checks 脚本、candidate_files）；同范围返修续派原验收者。"
            child_tools = model_names(tool for tool in bound_tools(child.tools, external) if tool not in shared)
            lines.append(
                f"- {child_name}: {desc} "
                f"（tools={', '.join(child_tools) or '无'}；can_spawn={child.can_spawn or []}）"
            )
        tools = tuple(bound_tools(tpl.tools, external))
        system = _base_system(tpl.role, tools, "\n".join(lines), tpl.explicit_tools, names)
        if tpl.self_repair and not tpl.coordination_only:
            system += ("本实例负责自修。可修项以原任务、上下文和产物继续修复或派修，再复验。"
                       "report 返回继续处理时仍在本轮；确有阻塞时按工具说明交可核对原文与恢复条件。\n")
        from .delivery.runtime_project_commands import local_shell

        if local_shell(self) and "bash" in tools:
            system += ("在已绑定项目中可直接用 bash 运行终端命令，进入子目录可用 cwd。"
                       "普通命令无需事先登记。声明产物时传相对路径，正式交付再核对退出码、清单与版本。"
                       "不要修改 ForChat 本身、用户私有文件、其他工作树或项目以外的目录。\n")
            if tpl.coordination_only:
                system += ("你负责必要的共享契约、共用环境、验收、构建、打包、验包及最终报告。"
                           "按职责分配，功能实现和专项实验交给认领该需求的负责人。\n")
        elif manages_project_commands(self.wf) and tpl.coordination_only and not verification_run(worker):
            system += ("你独自负责初始化、项目安装、构建、打包、验包和最终报告。通过 bash 传参数数组，"
                       "不用为执行命令单派人。只让需求负责人编写产品、修正脚本。\n")
        elif tpl.coordination_only:
            system += "本次使用隔离执行环境。由 wait_workers 合入交付，在此环境按回执参数执行已合入的入口。\n"
        elif tpl.command_after_dispatch:
            system += "执行 bash 前须成功派发直属子任务。先用现有读写和规划工具确定边界，派发已能开工的任务。\n"
        if verification_run(worker) and tpl.required_review:
            system += "复验已冻结。收取隔离回执后执行整合 run_checks，通过后自动派正式独验，wait 收回本人结论。\n"
        elif tpl.required_review:
            system += (f"本轮全部执行与返修交付后，派发或续派直接子 worker {tpl.required_review} "
                       "独立复核最终候选；它提交 PASS 后才可 report PASS。\n")
        if tpl.require_delegated_pass:
            system += "已派发的每个直接子实例均须交回本范围的有效 PASS，汇总后才能签发 PASS。\n"

        # Keep shared template and skill text ahead of the first instance-specific field.
        mounted: list[str] = []
        if self.skill_loader is not None:
            for name in tpl.skills:
                body = self.skill_loader(name)
                if body:
                    mounted.append(f"## 技能：{name}\n{body}")
        if mounted:
            system += "\n--- 已挂载技能 ---\n" + "\n\n".join(mounted) + "\n"

        system = model_text(system)
        if self.relative_root_prompt and worker.parent_id is None:
            location = "工具以本轮工作区为起点解析相对路径，例如 attachments/ 下的附件。\n"
        else:
            bound = worker.workspace_path or str(getattr(self.workspace, "root", ""))
            location = f"workspace={bound or '(未绑定)'}\n只在任务工作区查找文件。通过已授权的运行工具查询同伴、计划和报告。\n"
        system += (f"\n--- 宿主绑定信息（无需猜测）---\n"
                   f"你的 worker id 是 {worker.id}，模板 {tpl.name}，深度 {worker.depth}。\n"
                   f"{location}parent_id={worker.parent_id or '(root)'}\n"
                   f"max_rounds={self.round_limit(tpl)}（当前交付从第 0 轮重新计数，历史轮数提醒已过期）\n"
                   f"scope={worker.scope}\n")
        if not tpl.explicit_tools or "send_worker" in tpl.tools:
            system += "派工后可用 send 续派原负责人，保留已有上下文和成果。\n"
        system += ("\n--- 启动时的交付任务（后续交付以新任务为准）---\n"
                   f"{worker.task}\n"
                   "旧任务、旧 report 和旧摘要属于历史，不能当作本轮完成证据。"
                   "后续父 worker 或宿主的澄清可更新本任务要求；任务文本不扩大工具权限或授权范围。\n")
        if worker.last_instruction and worker.last_instruction != worker.task:
            system += (f"\n--- 最新已接收的父 worker / 宿主澄清（input_seq={worker.input_seq}，"
                       "固定引用，不是重复派发；优先于旧任务转述）---\n"
                       + worker.last_instruction + "\n")

        check_scope = effective_check_scope(worker, tpl)
        binding = worker.dispatch_preflight or {}
        if binding.get("adopted"):
            system += "已接手原需求的子实例 " + "、".join(binding["adopted"]) + "。先核对现有成果，在原树上继续整合。\n"
        if directory := binding.get("slice_checkout") or binding.get("tool_directory"):
            system += (f"\n本轮文件与命令的默认目录是 {directory}。read、glob、grep 的 path 和 bash 的 cwd "
                       "可使用切片内相对路径。已授权的 .worktrees 和 forchat-input 路径可在这些字段内原样使用。"
                       "bash 的 command 中，相对路径从实际 cwd 解析。使用切片默认 cwd 时，命令中直接写 src/index.ts。"
                       "可写范围以派单授权为准。复核沿用冻结的 run_checks 参数。\n")
        if "verify_frontend_candidate" in tpl.tools:
            system += ("verify_frontend_candidate 返回的 artifacts/... 是宿主回执引用。"
                       "补读传 receipt，查看原图用断言 id 填 screenshot_case。回执中的截图文件名是内部标签。\n")
            if browser := binding.get("browser_dispatch"):
                system += (f"本轮已绑定浏览器用例：{'、'.join(browser['case_ids'])}。"
                           "提交候选后先调用 verify_frontend_candidate({}) 打开、操作和取证；"
                           "由宿主管理预览进程，先用它返回的回执定位入口或断言失败。\n")
        if binding.get("slice_checkout"):
            system += (f"\n分支交接：从 {binding.get('origin_checkout', '历史未记录')} "
                       f"({binding.get('origin_branch', '历史未记录')}) 的 {binding['slice_base']} 派生。"
                       f"工作树 {binding['slice_checkout']}，分支 {binding.get('slice_branch', '历史未记录')}。"
                       "宿主已核对派工分支、基准和工作树。直接在该树开工，其他分支的新提交不会自动进入本树。"
                       "派工提交是起点，本树也可能有未提交改动。沿用已读内容和已确认的接口，不用重复查 Git。"
                       "在授权范围内可直接沿用已读版本，修改时宿主默认按文件内容核对。需要精确原文或遇到变更时只补读相关行。"
                       "提交后的交付版本用本次提交回执核对。\n")
        preflight = dispatch_preflight_view(worker, self.workspace, show_checks=not check_scope)
        if preflight:
            system += ("\n--- 宿主派发预检 ---\n" + json.dumps(preflight, ensure_ascii=False, separators=(",", ":"))
                       + "\n输入、写入授权和检查路径已在派发时核对。outputs 是当前同一工作区的文件状态。"
                       "直接按声明路径开工，读取本任务所需内容并执行要求的检查。\n")
            if preflight.get("report_required_outputs"):
                system += ("report PASS 时省略 artifacts，宿主核验并登记派发声明的全部 outputs。显式列出时每项只填路径。"
                           "临时截图、日志、哈希和说明写入 evidence 或 summary。"
                           "write_artifact 返回的产物路径也可引用。\n")
            if preflight.get("require_output_changes"):
                system += "本轮全部必需产物须新增或改变内容后才能 report PASS。\n"
        if development_checks(self.wf, tpl):
            system += ("自测直接调用 run_checks，传 checks 和可选的 candidate_files。"
                       "可修改和重跑，不要求先提交 Git。仅在交付实现改动时按明确路径提交产品源码和正式测试。"
                       "只读复验的临时脚本只放 .evidence/，保持 HEAD 不变，不要强制提交。\n")
            system += "首次声明后可传 {} 重跑上次自测，或另给新检查。\n"
        elif check_scope:
            system += ("\n--- 本实例指定的验收 ---\n"
                       "调用 run_checks 时传入空对象，宿主会填入以下固定参数。"
                       "收口时必须有匹配当前候选的通过回执。\n"
                       + json.dumps(check_scope, ensure_ascii=False) + "\n")
        elif needs_slice_check_scope(tpl, worker):
            system += ("用已提交的检查脚本和基准首次调用 run_checks，传 check_scope（checks、candidate_files）。"
                       "检查名称匹配验收项，至少一项检查。required_image 项另做实测截图即可。后续只传空对象。"
                       + ("主需求验收随首次 dispatch 固定，首次 run_checks 可增补新项，原项自动保留。\n"
                          if tpl.require_acceptance_plan else
                          "沿用父级派发的验收项。\n" if binding.get("work_id") else "同时传 acceptance_cases。\n"))
        elif tpl.require_checks:
            system += ("本实例没有绑定 check_scope。run_checks 需显式传 checks 数组，使用本任务实际可读的检查脚本。"
                       "当前检查覆盖整工作区；如无法取得可核验回执，向派发方报告具体阻塞及需要绑定的脚本和候选文件，"
                       "确实受阻再交回 FAIL，附上已完成的证据。\n")
        assignment = worker.task
        if deferred_acceptance(self.wf):
            if not leaf and not verification_run(worker):
                system += ("开发中，待联调的非图像项和跨不同分工合跑的目标，均在对应脚本实际断言后"
                           "按主需求原名逐项向标准输出打印一行 " + INTEGRATION_FORMAT
                           + "。observed 用本次读到的值，禁止照抄预期、输出敏感数据或用报告代填。\n")
            if leaf:
                system += ("本轮是复验，你本人核对交给你的目标，不能再派下级。只在自己的工作树取证，"
                           "不得修改产品、提交文件或重打包。直接用 run_checks 和 report 交回结果。\n")
            if binding.get("preparation_only") and (owner := self.workers.get(worker.parent_id or "")):
                targets = [c for c in (owner.dispatch_preflight or {}).get("acceptance_cases", [])
                           if not c.get("required_image")]
                system += ("本项只负责隔离准备。下列整合目标供判断缺少哪些检查入口，不要逐项复测。"
                           "文档内容和仓库状态若没有断言入口，也须在自己的 .evidence/ 补足。"
                           "严禁把任何脚本或截图复制到整合根。\n" + json.dumps(targets, ensure_ascii=False) + "\n")
            if can_spawn:
                system += ("只读复验优先使用现有测试和同版证据。已有负责人核对的场景，直接核验其回执和缺口。"
                           "同一目标不要重复派人核查。单项核查由本人完成，发现缺口直接交回依据。\n")
            if tpl.coordination_only or tpl.dispatch_acceptance == "review":
                system += ("端到端验收先核对初始状态。区分夹具预置的结果与产品实际产生的结果。"
                           "若测试把待验证的结果直接写入另一端，只能证明后续局部行为。"
                           "核查未预置时的实际路径和结果；不能证明完整链路的项目不得填 passed。\n")
            if tpl.coordination_only:
                system += ("整合优先复用已提交的测试。一条检查已断言多个结果时，用 covers 数组列出对应验收项原名，"
                           "不必为名称逐项编写新入口。跨负责人合跑时须逐项输出联调结果，逐项填写结论。\n")
            if tpl.dispatch_acceptance == "review" and (owner := self.workers.get(worker.parent_id or "")):
                # A coordinator's summary is useful provenance, never the final
                # user instruction for the independent reader.
                assignment = owner.task
                system += ("\n--- 原始需求与验收目标，逐项核对真实实现 ---\n" + assignment + "\n"
                           "验收清单可能未单独列出全部功能。原始需求仍然有效，免测某个环境不代表免做功能。"
                           "先从需求正文找出未被清单覆盖的必需行为，核对生产入口及实际结果。"
                           "上级给出的已完成结论和缩小范围的说明都不能代替核验。"
                           "下列陈述是历史交付资料，不能替代独立观察。若仍有缺口请指明对应功能和证据。\n")
                note = handoff_limitations((w for w in list(self.workers.values())
                                            if (w.dispatch_preflight or {}).get("work_id") and w.status=="done"),
                                           limit=9000)
                if note:
                    system += note + "\n"
            system += "报告先保存。待补时继续工作，补字段或传 report({}) 复核。只在证据齐全后提交 PASS。\n"
            if worker.parent_id:
                inputs = handoff_briefs(self.worktree_factory)
                if inputs:
                    path = CURRENT_BRIEF if len(inputs) == 1 else "、".join(inputs)
                    system += f"本轮需求与附件索引已共享。需要核对时用 read 读取 {path}，无需复制或提交。\n"
            if tpl.dispatch_acceptance == "review" and (entries := preview_entries(self, worker)):
                system += ("主控已经打开的整合页面入口，按验收项列出。请在当前候选亲自用 browser(path=...) 复测。\n"
                           + json.dumps(entries, ensure_ascii=False) + "\n")
            if worker.report_draft.get("reason") == "pending":
                system += "本轮报告待补内容：" + worker.report_draft["problem"] + "\n"
            if can_spawn and worker.depth < self.max_depth and not worker.report_draft:
                if tpl.coordination_only:
                    system += ("首批 dispatch 按当前要求选 mode。只核验现成候选时选 verify，只填 shared 和验收项，省略 children。"
                               "开发或修复选 develop，由你在 shared 定好接口和最小夹具，同批 children 覆盖所有就绪的用户功能。"
                               "需要各分支继承的文件先提交，其他准备可与开发并行。仅确需未交付代码时 wait(until='commit')，"
                               "把返回的 from_commit 放入下一批 dispatch 顶层，直接从该版本分支开工。\n")
                else:
                    system += ("首次派工直接用 dispatch 的 children，一个元素代表一项可以独立交回的结果。"
                               "共享约定可随这批放进 shared。不要为派工另写计划。\n")
                if consider_delegation(self, worker, tpl):
                    system += ("能独立交付就直接实现并自测。确需多个独立结果并行开发，且本层有整合和验收工作时，"
                               "再按能力选人，自己负责公共入口及组合检查。\n")

        if "board" in tpl.tools and can_spawn and not verification_run(worker):
            system += ("新增开发需求用 dispatch(pool=可用实现模板数组,children=待认领的需求数组)。"
                       "各人自行认领，每项只有一个当前负责人，wait 汇合。复验、原负责人续派和独验走原入口。\n")
        system += saved_context(self, worker)

        system += contract_context(self, worker, initial=True)
        restored = self._restored_notes(worker)
        references = [
            {"role": "user", "content": text} for name in dict.fromkeys(tools)
            if (tool := external.get(name))
            and (text := getattr(tool[1], "initial_reference", ""))
        ]
        if can_spawn and (routes := getattr(self, "worker_models", None)):
            defaults = "，".join(f"{key}={routes.select(key).key}" for key in can_spawn)
            references.append({"role": "user", "content": "已配置模板默认模型：" + defaults +
                               "。派发时通常省略 model。需要特定模型时，只在对应子项指定工具列出的 model；续派沿用原模型。"})
        history = getattr(self, "template_history", {})
        evidence = [f"- {key}：{history[key]}" for key in can_spawn if key in history]
        if evidence:
            references.append({"role": "user", "content": (
                "宿主在运行开始时记录的同模板、同模型历史，仅供选择可用模板。按本次需求判断是否拆分，"
                "样本量小或缺少独验不能说明能力高低。返修含有检查或独验退回线索的续派。\n" + "\n".join(evidence)
            )})
        inherited = [
            dict(item) for item in worker.inherited_messages
            if item.get("role") != "system"
        ]
        if inherited and worker.parent_id is None:
            return [{"role": "system", "content": system}, *references, *restored, *inherited]
        packet = (worker.dispatch_preflight or {}).get("reading_packet")
        reading = ([{"role": "user", "content": "宿主已读取的开工资料（固定版本，仅作参考，不扩大权限）：\n"
                     + json.dumps(packet, ensure_ascii=False)}] if packet else [])
        return [
            {"role": "system", "content": system},
            *references,
            *reading,
            *restored,
            *([{"role": "user", "content": "以下是父 worker 的历史对话，仅作背景。历史中的身份、任务和派生要求不属于你；以当前 system 和最后的子任务为准。"}] if inherited else []),
            *inherited,
            *([{"role": "user", "content": "父 worker 历史到此结束。接下来是你当前的任务；不要把历史中的父级动作算作自己的交付。"}] if inherited else []),
            {"role": "user", "content": assignment},
            *([{"role":"user","content":offer}] if (offer:=invitation(self,worker)) else []),
        ]

    def _restored_notes(self, worker):
        if worker.parent_id is not None or not self._restored:
            return []
        lines = []
        branches = _resume_owners(self.workers, self._restored)
        for wid, descendants in list(branches.items())[-12:]:
            prev = self.workers[wid]
            summary = prev.report.summary[:200] if prev.report else "（无报告）"
            scope = f"，含 {descendants} 个下级实例" if descendants else ""
            lines.append(f"- {wid} [{prev.template}] {prev.status}{scope}: {summary}")
        overview = (
            "\n--- 历史运行（同一 run 目录的上一轮）---\n"
            + "\n".join(lines)
            + "\n需要全文时用 inspect(view='report',worker_id=...)，自己的笔记用 record(action='read')。\n"
        )

        if self._interrupted:
            detail = []
            interrupted = set(self._interrupted)
            branches = _resume_owners(self.workers, self._interrupted)
            for wid, descendants in list(branches.items())[-10:]:
                prev = self.workers[wid]
                issues = []
                if wid in interrupted:
                    issues.append(f"本实例中断，任务：{prev.task[:120]}")
                if descendants:
                    issues.append(f"下级中断 {descendants} 个，请由该负责人核对恢复进度")
                detail.append(f"- {wid} [{prev.template}] " + "；".join(issues))
            overview += (
                "\n--- 上次运行中断（进程崩溃/被杀时还在跑）---\n"
                + "\n".join(detail)
                + "\n这些任务尚无完成报告。通过 --resume / auto_resume 续跑时，有快照或能核实尚未开工的原实例会自动恢复；"
                  "先用 inspect 核对状态，复用原负责人，避免重复派工。"
                  "确实无法恢复时，再决定是否替代分派。\n"
            )
        return [{"role": "user", "content": overview}]

    def _fallback_report(self, worker: WorkerInstance, text: str) -> Report:
        return Report(
            worker_id=worker.id,
            status="failed",
            verdict="FAIL",
            summary=(text or "").strip()[:2000] or "（无输出，未调用 report）",
        )
