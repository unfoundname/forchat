"""Run ordinary project commands without treating them as acceptance steps."""
import os
import re
from contextlib import contextmanager
from copy import deepcopy
from math import inf, isfinite
from subprocess import SubprocessError
from uuid import uuid4

from ...command_result import command_outcome, project_argv, shell_receipt, validate_expectation
from ...primitives.environment import LocalDevelopment, ProjectIsolation
from ...primitives.git_args import direct_git_update, powershell_inspection
from ...primitives.workspace import worker_root
from ...worktree import git_at
from ..candidate_verification import verification_run
from ..dispatch_acceptance import before_command
from ..workflow_gates import manages_project_commands
from .delivery_commands import delivery_command_problem, retained_builds
from .delivery_records import command_advanced, integration_tip
from .entry_command_plan import bind_entry_command_plan, owns_entry_command_plan
from .package_commands import package_invocation
from .project_delivery import project_scripts, project_step


def local_shell(runtime):
    return isinstance(getattr(runtime, "isolation", None), LocalDevelopment)


@contextmanager
def observe_project_commit(runtime, worker, call, args, execution):
    """Record the coordinator's own Git steps, independently of check and review receipts."""
    if (not local_shell(runtime) or worker.parent_id or worker.scope or verification_run(worker)
            or not (worker.dispatch_preflight or {}).get("integration_base")
            or not runtime.wf.workers[worker.template].coordination_only
            or not runtime.worktree_factory or not runtime.workspace
            or powershell_inspection(args.get("command"))):
        yield
        return
    factory, project = runtime.worktree_factory, runtime.workspace.root
    action = "ForChat/" + uuid4().hex
    execution["reflog_action"] = action
    try:
        previous, branch = factory.position(project)
    except (OSError, RuntimeError, ValueError, SubprocessError):
        previous = None
    yield
    if previous is None:
        return
    try:
        target, current = factory.position(project)
        if target == previous:
            return
        if (current == branch and branch != "HEAD" and previous == integration_tip(runtime, worker)
                and factory.contains(previous, target) and command_advanced(project, previous, target, action)):
            diff = git_at(project, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z",
                          previous, target, "--", timeout=15)
            retained = [] if diff.returncode else retained_builds(
                runtime, worker, set(diff.stdout.split("\0")) - {""}, previous, project, target=target)
            with runtime._lock:
                if previous == integration_tip(runtime, worker) and factory.position(project) == [target, branch]:
                    runtime.log.append("integration_advanced", worker_id=worker.id, delivery=worker.delivery,
                                       previous=previous, target=target, branch=branch,
                                       tool_call_id=call.get("tool_call_id"), retained_builds=retained)
                    execution["commit_notice"] = f"已记录主控提交 {target}。仍需在最终候选上验收和独验。"
                    return
    except (OSError, RuntimeError, ValueError, SubprocessError):
        pass
    execution["commit_notice"] = ("整合根的提交已变动，无法核对来源。请检查分支、提交链和外部修改，"
                                  "重复验收或追加派工不能补齐未登记的提交。")


def production_command_problem(runtime, worker, tool, args):
    """Only the entry's own delivery operation can produce distribution packages."""
    if tool not in {"bash", "run_checks"} or not isinstance(args, dict) or not manages_project_commands(runtime.wf):
        return ""
    root = worker_root(worker, runtime.workspace)
    if tool == "bash":
        if local_shell(runtime):
            return ""
        scripts = project_scripts(root, args.get("cwd", "."))
        if worker.id == runtime._root_id or not package_invocation(args.get("command"), scripts=scripts):
            return ""
    else:
        scope = args.get("check_scope", args)
        if not isinstance(scope, dict):
            return ""
        checks = scope.get("checks") or (worker.check_scope or {}).get("checks")
        if not isinstance(checks, list):
            return ""
        for check in checks:
            if not isinstance(check, dict) or not isinstance(script := check.get("script"), str):
                continue
            params = check.get("args") or []
            if not isinstance(params, list):
                continue
            scripts = project_scripts(root, check.get("cwd", "."))
            if script.endswith("package.json"):
                command = ["npm", *params] if params[:1] in (["run"], ["test"]) else params
            elif script.endswith((".py", ".js", ".mjs", ".cjs")):
                command = ["python" if script.endswith(".py") else "node", script, *params]
            else:
                command = [script, *params]
            if package_invocation(script, scripts=scripts) or package_invocation(command, scripts=scripts):
                break
        else:
            return ""
    return ("打包统一由主控在整合根通过 bash 执行。实现者只交付入口与产物路径，"
            "自测用局部构建或夹具，run_checks 和独验使用只读验包入口。")


def recover_inspection(raw):
    """Recover a missing pair of JSON quotes only for complete local inspection requests."""
    if os.name != "nt" or not isinstance(raw, str) or len(raw) > 4000:
        return None
    found = re.fullmatch(r'\s*\{\s*"command"\s*:\s*([a-zA-Z][^{}\r\n]*?)(,\s*"cwd"\s*:\s*"\.")?\s*}\s*', raw)
    if not found:
        return None
    for item in found[1].split(";"):
        item = item.strip()
        if not (powershell_inspection(item) or re.fullmatch(
                r'(?i)(?:(?:python3?|py(?: -3)?) --version|echo "[-= ]{1,64}"|'
                r'Get-ChildItem(?: -Force)?(?:\s*\|\s*Select-Object [A-Za-z]+(?:,[A-Za-z]+)*)?)', item)):
            return None
    return {"command": found[1], **({"cwd": "."} if found[2] else {})}


def project_commands_open(runtime):
    return local_shell(runtime) or (
            getattr(runtime, "workspace", None) is not None and runtime.wf.name == "heavy"
            and isinstance(getattr(runtime, "isolation", None), ProjectIsolation)
            and not runtime.allow_host_paths)


def project_command_spec(spec):
    opened = deepcopy(spec)
    function = opened["function"]
    function["description"] += (" 工作区内可执行普通命令，无需列入开工验收计划。已登记的参数数组默认按正式验收执行。"
                                "正式验收使用派单目录、已声明产物和原始输出，优先使用计划中的超时设置。"
                                "要直接诊断同一命令，填 diagnostic:true。诊断结果不生成正式回执。"
                                "主控用单独的命令数组与 observe_outputs 声明文件或目录。"
                                "复合命令、管道只记执行结果，不能证明由哪一步产出文件。")
    function["parameters"]["properties"]["diagnostic"] = {
        "type": "boolean", "description": "按普通命令执行，不进入正式验收阶段。",
    }
    return opened


def command_waits_for_dispatch(runtime, template, worker):
    return template.command_after_dispatch and worker is not None and worker.id not in runtime._dispatched_parents


def command_expectation(args, pending, template, ordinary=False):
    keys = ("expected_exit", "expected_diagnostic")
    if not any(k in args for k in keys):
        return pending[0] if pending else {}
    if pending or not ordinary and (template.coordination_only or template.command_scope):
        raise ValueError("固定命令使用原计划的预期结果，不能在执行时改写")
    validate_expectation(args, "bash")
    return {k: args[k] for k in keys if k in args}


def record_command_outcome(worker, command, result, expected, pending, execution):
    outcome = command_outcome(expected, shell_receipt(command, {"result": result}), execution)
    if pending:
        outcome["passed"] &= bool(worker.acceptance_receipts.get(expected["name"], {}).get("ok"))
    elif outcome["expected_exit"]:
        note = ("负测符合预期，退出码和诊断均匹配。" if outcome["passed"] else
                f"负测未通过，应退出 {outcome['expected_exit']} 且输出预期诊断。")
        output, marker, data = result.partition("\n@@COMMAND_OBSERVATIONS ")
        result = output + "\n" + note + marker + data
    execution["outcome"] = outcome
    return result


def prepare_shell(runtime, template, worker, submitted, plan, background):
    """Try to attest an exact invocation. Unbound local commands still reach the shell."""
    args = dict(submitted)
    local = local_shell(runtime)
    if local and background and "timeout_seconds" not in args:
        remaining, reason = runtime._wait_time_remaining(worker, inf)
        if remaining <= 0:
            return args, None, False, False, "错误：" + reason, ""
        if isfinite(remaining):
            args["timeout_seconds"] = remaining
    if local and verification_run(worker) and direct_git_update(args.get("command")):
        return args, None, False, False, "错误：本轮只读复验已冻结提交。请仅运行检查，在原工作树保留证据。", ""
    if local and args.get("diagnostic") is True:
        args.pop("diagnostic")
        return args, None, True, True, "", ""
    if local and "diagnostic" in args:
        if not isinstance(args["diagnostic"], bool):
            return args, None, True, False, "错误：diagnostic 须为布尔值", ""
        args.pop("diagnostic")
    original = dict(args)
    try:
        if plan is not None:
            if local:
                # A relative location or shell program never inherits the proof
                # identity of a different invocation at the integration root.
                from ...powershell_session import worker_shell

                session = worker_shell()
                if args.get("cwd") in (".", ""):
                    args.pop("cwd")
                if session and session.cwd and session.cwd != runtime.workspace.root and not original.get("cwd"):
                    return original, None, True, True, "", ""
                text = args.get("command")
                if isinstance(text, str) and re.fullmatch(r"[\w./:@+= -]+", text):
                    args["command"] = project_argv(text)
            plan = project_step(runtime, worker, args, plan, background=background, local=local)
        ordinary, diagnostic, refusal = command_execution_mode(runtime, template, worker, args, plan)
    except (OSError, RuntimeError, ValueError, SubprocessError) as exc:
        ordinary, diagnostic, refusal = False, False, f"错误：{exc}"
    if local and refusal and "acceptance_cases" not in original:
        reason = refusal.removeprefix("错误：")
        note = ""
        if "主控只能用" in reason and package_invocation(original.get("command")):
            note = ("\n本次按普通命令执行。未匹配单一打包入口，不能自动绑定构建提交和产物。"
                    "保留已有产物先验包。后续正式打包用单独的 command 数组和 observe_outputs，"
                    "环境设置、管道和其他命令分开执行。")
        elif "主控只能用" not in reason and not reason.startswith("普通预览"):
            note = "\n本次按普通命令执行，未计入交付凭证。" + reason
        return original, None, True, True, "", note
    if local and plan and not refusal:
        args["cwd"] = "."
    return args, plan, ordinary, diagnostic, refusal, ""


def command_execution_mode(runtime, template, worker, args, plan):
    if local_shell(runtime) and not template.coordination_only and "acceptance_cases" not in args:
        return True, False, ""
    if "preview" in args and (not isinstance(args["preview"], dict) or template.command_scope
            or template.dispatch_acceptance == "commands" or template.coordination_only
            or set(args) - {"command", "preview", "timeout_seconds", "cwd"}):
        return False, False, "错误：普通预览只接受 command 数组和 preview 配置。主控直接执行已登记的预览命令。"
    if verification_run(worker) and direct_git_update(args.get("command")):
        return False, False, ("错误：只读复验保留当前提交。临时检查只在原工作树的 .evidence/ 修改，"
                              "用原参数 run_checks 后列入 candidate_files 和报告 artifacts。无需暂存、提交或重置。")
    if template.coordination_only:
        if problem := delivery_command_problem(runtime, worker, args, plan):
            return False, False, "错误：" + problem
        return False, False, ""
    if owns_entry_command_plan(template, worker):
        if "acceptance_cases" in args:
            return False, False, bind_entry_command_plan(runtime, worker, template, args)
        if set(args) != {"command"} or not isinstance(args["command"], list):
            return False, False, "错误：只执行已冻结的交付命令，请原样传 command 参数数组。"
        return False, False, ""
    ordinary = project_commands_open(runtime)
    diagnostic = args.pop("diagnostic", False) if ordinary else False
    if type(diagnostic) is not bool:
        return ordinary, False, "错误：diagnostic 须为布尔值"
    if not ordinary and command_waits_for_dispatch(runtime, template, worker):
        runtime.log.append("tool_rejected", worker_id=worker.id, tool="bash", reason="dispatch_required")
        return False, False, ("错误：本模板须先派发一项已就绪的独立任务；"
                              "子任务获接单后即可执行命令。")
    return ordinary, diagnostic, ""


def prepare_command_case(runtime, worker, template, args, call_event, *, ordinary, diagnostic):
    if diagnostic or template.dispatch_acceptance != "commands":
        return None, ""
    pending, note = before_command(runtime, worker, args, command_scope=template.command_scope,
                                   allow_unplanned=ordinary)
    if not note:
        if pending:
            # The caller can request diagnostic witnesses, but formal evidence is
            # supplied by the frozen case and the host's output inspection.
            for key in ("cwd", "observe_outputs", "output_contains"):
                args.pop(key, None)
            if "timeout_seconds" in pending[0]:
                args["timeout_seconds"] = pending[0]["timeout_seconds"]
        return pending, ""
    reused = note.startswith("已复用")
    runtime.log.append("acceptance_case_reused" if reused else "acceptance_case_blocked",
                       worker_id=worker.id, delivery=worker.delivery, call_ts=call_event["ts"], detail=note)
    if reused:
        return None, note
    if ordinary and local_shell(runtime):
        # This command can run, but cannot claim the blocked formal check.
        runtime.log.append("command_unbound", worker_id=worker.id, tool="bash", detail=note)
        return None, ""
    if ordinary:
        return None, (f"未执行正式验收：{note}\n"
                      "需要核对环境或中间结果时，可用同一工具传 diagnostic:true 直接运行，取得普通执行结果。")
    return None, "未执行：" + note
