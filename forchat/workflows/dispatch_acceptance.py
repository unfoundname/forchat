"""Freeze dispatch criteria and enforce their evidence at execution and sign-off."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from subprocess import SubprocessError

from ..check_evidence import candidate_fingerprints
from ..check_specs import check_key, require_target_coverage
from ..command_result import command_outcome, shell_receipt, validate_expectation
from ..primitives.check_receipt import scope_baseline
from ..primitives.runtime_images import validate_image_path
from ..primitives.workspace import command_output_problem, worker_root
from .check_binding import review_candidate_problem
from .command_scope import (
    ScopedCommand,
    command_output_state,
    formal_command_options_problem,
    match_scoped_command,
    parse_command_scope,
    validate_planned_command_scope,
)
from .delivery.workbench_evidence import (
    clean_workbench_head,
    opted_workbench_head,
    planned_commands,
    validate_registered_package_plan,
)
from .dispatch_inventory import command_paths
from .integration import stale_integration_notice
from .runtime_acceptance import frozen_check_states
from .visual_evidence import required_image_problem
from .workflow_gates import can_bootstrap_check_scope


def prepare_dispatch_cases(runtime, worker, tpl, child_tpl, template, args, scope, root, child_scope, checkout, *, preview=False):
    script = child_tpl.shared_check_script
    bound_tree = checkout.get("slice_checkout") or (worker.dispatch_preflight or {}).get("slice_checkout")
    if script and bound_tree:
        script = f"{bound_tree}/{script}"
    coordinator = child_tpl.coordinates_dispatch_cases
    if child_tpl.dispatch_acceptance == "review":
        coordinator = (tpl.dispatch_acceptance in ("states", "requirement") and not tpl.shared_check_script
                       and tpl.required_review == template and bool(worker.check_scope))
    mode = child_tpl.dispatch_acceptance
    if mode == "requirement":
        mode = "states" if scope else "milestones"
        coordinator = False
    elif not scope and "acceptance_cases" not in args and can_bootstrap_check_scope(child_tpl):
        mode = ""
    plan = prepare_cases(args, mode, worker, scope, root,
                         runtime.guard, child_scope, child_tpl.owner_stages, script,
                         coordinator=coordinator, grouped=tpl.defer_acceptance and mode == "review",
                         fixed_root_scope=runtime._fixed_check_scopes.get(worker.template)
                         if worker.parent_id is None else None)
    plan.update(checkout)
    validate_planned_command_scope(plan, child_tpl.command_scope if child_tpl.dispatch_acceptance == "commands" else None)
    if runtime.wf.name == "heavy" and template == "workbench":
        validation_plan = plan
        if preview and not checkout.get("slice_checkout"):
            validation_plan = {**plan, "slice_checkout": bound_tree or "."}
        validate_registered_package_plan(runtime.dir, validation_plan)
    return plan


def prepare_cases(args, mode, parent, scope, root, guard, child_scope, owner_stages=None,
                  shared_check_script="", coordinator=False, *, fixed_root_scope=None, grouped=False):
    if not mode and coordinator and args.get("acceptance_cases"):
        mode = "milestones"
    if not mode:
        if "acceptance_cases" in args:
            raise ValueError("该模板未启用 acceptance_cases")
        return {}
    if root is None:
        raise ValueError("签收计划需要绑定共享工作目录")
    parent_binding = parent.dispatch_preflight or {}
    inherited = parent_binding.get("acceptance_cases", [])
    cases = args.get("acceptance_cases")
    if mode in ("states", "review") and not scope:
        raise ValueError("状态验收缺少候选与检查范围")
    aggregate_review = mode == "review" and coordinator
    if aggregate_review:
        fixed_baseline = (fixed_root_scope or {}).get("baseline")
        if (not inherited and fixed_baseline and scope == fixed_root_scope.get("scope")
                and fixed_baseline == parent_binding.get("check_scope_baseline")):
            inherited = frozen_check_states(scope)
        if not inherited or scope != parent.check_scope:
            raise ValueError("统筹独验必须沿用派工冻结的原检查范围，省略 check_scope 可直接继承。")
    elif shared_check_script:
        def targets(binding):
            return {key for item in (binding or {}).get("checks", []) if (key := check_key(item))
                    and key[0] == shared_check_script and key[2] and all(s.strip() for s in key[2])}

        current = targets(scope)
        if not current:
            raise ValueError(f"请在 check_scope.checks 绑定共享验收入口 {shared_check_script}，args 指明目标场景。")
        if mode == "review" and not targets(parent.check_scope).issubset(current):
            raise ValueError("复核须沿用原派工的共享入口及场景参数；省略 check_scope 可直接继承。")
    if mode == "review" and inherited and "command" not in inherited[0]:
        # Named selections refer to the already frozen contract. Preserve the
        # owner's exact setup and expected result even if the reviewer paraphrases.
        if cases is None or (isinstance(cases, list) and len(cases) == len(inherited)
                and all(isinstance(case, dict) and set(case) == {"name", "setup", "expected"}
                        and isinstance(case["name"], str) for case in cases)
                and {case["name"] for case in cases} == {case["name"] for case in inherited}):
            cases = inherited
        if cases != inherited:
            raise ValueError("复核必须覆盖原页面派工时的状态、触发条件和预期。"
                             "请从本次派单省略 check_scope 和 acceptance_cases，由宿主沿用原范围和条目。"
                             "补充观察可写进 task，避免改动已冻结的必验清单。")
        missing = set((parent.check_scope or {}).get("candidate_files", [])) - set(scope["candidate_files"])
        if missing:
            raise ValueError("复核必须覆盖原页面派工时的候选文件。请补入 check_scope.candidate_files："
                             + "、".join(sorted(missing)))
    if not isinstance(cases, list) or not cases:
        raise ValueError("开工前须提交完整 acceptance_cases")
    fields = {"name", "setup", "expected"}
    allowed = fields | {"owners", "required_image"} if mode != "commands" else fields | {
        "command", "inputs", "outputs", "after", "timeout_seconds", "expected_exit", "expected_diagnostic",
    }
    names = set()
    images: set[str] = set()
    produced: dict[str, set[str]] = {}
    commands = set()
    for index, case in enumerate(cases, 1):
        if mode == "milestones" and isinstance(case, dict) and {"command", "inputs", "outputs", "after"} & case.keys():
            raise ValueError("统筹的 acceptance_cases 只包含 name、setup、expected 和可选 owners。"
                             "完整命令规格可写入统筹 task，由统筹派执行模板时填写。")
        if not isinstance(case, dict):
            raise ValueError(f"验收第 {index} 项应填写 name、setup 和可检验的 expected。")
        if extra := set(case) - allowed:
            raise ValueError(f"验收第 {index} 项不支持字段 {'、'.join(sorted(extra))}，补充说明请写入任务正文。")
        if absent_text := [k for k in sorted(fields) if not isinstance(case.get(k), str) or not case[k].strip()]:
            raise ValueError(f"验收第 {index} 项须补充非空文本 {'、'.join(absent_text)}。")
        name = case["name"]
        if "required_image" in case:
            validate_image_path(case["required_image"], seen=images)
        owners = case.get("owners")
        if owners is not None:
            if not isinstance(owners, list) or not owners or not all(isinstance(v, str) and v.strip() for v in owners):
                raise ValueError(f"{name} 的 owners 须列出实际职责键")
            if len(set(owners)) > 1 and not (coordinator or mode == "review" and cases == inherited):
                raise ValueError(f"{name} 涉及多个负责人，须由统筹在整合候选执行")
            if len(set(owners)) > 1 and name not in {c.get("name") or c["script"] for c in (scope or {}).get("checks", [])}:
                raise ValueError(f"跨页用例 {name} 须绑定统筹自己的整合检查")
        if name in names:
            raise ValueError(f"验收项重复：{name}")
        if mode == "commands":
            timeout = case.get("timeout_seconds", 120)
            if type(timeout) not in (int, float) or not 1 <= timeout <= 600:
                raise ValueError("timeout_seconds 超出 bash 的 1–600 秒范围")
            if not isinstance(case.get("command"), list):
                raise ValueError(f"{name} 的 command 须是参数数组")
            validate_expectation(case, name)
            inputs, outputs = command_paths(case, "inputs"), command_paths(case, "outputs")
            if not inputs or {Path(p) for p in inputs}.intersection(map(Path, outputs)):
                raise ValueError(f"{name} 需要前置输入，输入与生成物路径须分开")
            for path in (*inputs, *outputs):
                if (root / path).is_dir():
                    raise ValueError(f"{name} 须绑定普通文件，{path} 是目录。请填写具体输入文件或生成物清单")
            spec = {"command": case.get("command"), "outputs": outputs} if outputs else case.get("command")
            command, = parse_command_scope([spec])
            if command.argv in commands:
                raise ValueError("同一命令只能认领一个签收项")
            commands.add(command.argv)
            deps = case.get("after", [])
            if not isinstance(deps, list) or any(not isinstance(d, str) or d not in names for d in deps):
                raise ValueError(f"{name} 的 after 只能引用清单中已声明的项")
            for dependency in deps:
                if produced[dependency] and not produced[dependency].intersection(inputs):
                    raise ValueError(f"{name} 的 inputs 须列出实际消费的 {dependency} 产物")
            produced[name] = set(outputs)
            if problem := command_output_problem(root, command, guard, child_scope, parent.scope):
                raise ValueError(str(problem))
            for path in inputs:
                if not (root / path).resolve().is_relative_to(root):
                    raise ValueError(f"输入越界：{path}")
                for granted in (parent.scope, child_scope):
                    if guard and (problem := guard("read", json.dumps({"path": path}), granted)):
                        raise ValueError(problem)
        names.add(name)
    plan: dict = {"acceptance_cases": copy.deepcopy(cases)}
    if owner_stages:
        owner = args.get("dedupe_key")
        if not isinstance(owner, str) or not owner.startswith("owner:") or not owner[6:].strip():
            raise ValueError("工程派单须声明稳定的 owner: 职责键")
        required = owner_stages.get(owner.strip(), {})
        by_name = {case["name"]: case for case in cases}
        for name, deps in required.items():
            if name not in by_name or not set(deps) <= set(by_name[name].get("after", [])):
                raise ValueError(f"{owner} 缺少必验阶段 {name} 或前置项 {deps}")
            if by_name[name].get("expected_exit", 0):
                raise ValueError(f"{owner} 的必验阶段 {name} 须为退出码 0 的正例")
            if deps and any(name in prior for prior in required.values()) and not by_name[name].get("outputs"):
                raise ValueError(f"作为后续签收依据的阶段 {name} 须声明生成物 outputs")
        if required:
            plan["acceptance_owner"] = owner.strip()
    if mode in ("states", "review"):
        checks = scope["checks"]
        required = {case["name"] for case in cases if "required_image" not in case}
        require_target_coverage(checks,names,required if not coordinator or grouped else set(),grouped=grouped)
        if len({check_key(c) for c in checks}) != len(checks):
            raise ValueError("不同状态须由可区分的脚本或参数执行")
        baseline = scope_baseline(root, scope)
        if not baseline:
            raise ValueError("无法锁定状态检查脚本与基准文件")
        if aggregate_review and baseline != parent_binding.get("check_scope_baseline"):
            raise ValueError("统筹的冻结基准已变化，须按原检查基准恢复，或由派发方确认新版范围后复验。")
        plan["check_scope_baseline"] = baseline
    if mode == "review":
        versions = candidate_fingerprints(root, scope["candidate_files"])
        if versions is None:
            raise ValueError("复核开工前须取得所有候选文件的当前哈希")
        plan["review_candidate"] = versions
        if parent_template := getattr(parent, "template", None):
            plan["review_parent"] = {"template":parent_template, "slice_base":parent_binding.get("slice_base")}
    return plan


def _prior_receipts(case, worker):
    identities = {}
    for dep in case.get("after", []):
        receipt = worker.acceptance_receipts[dep]
        content = [receipt["inputs"], receipt["outputs"], receipt["prior"]]
        if "source_commit" in receipt:
            content.extend((receipt["source_commit"], receipt["created"]))
        identities[dep] = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    return identities


def _valid_cases(cases, worker, root, target=None, source_commit=None):
    needed = {target} if target else {case["name"] for case in cases}
    for case in reversed(cases):
        if case["name"] in needed:
            needed.update(case.get("after", []))
    hashes = {}
    valid: set[str] = set()
    for case in cases:
        name = case["name"]
        receipt = worker.acceptance_receipts.get(name, {})
        if (name not in needed or not receipt.get("ok") or receipt.get("exit_code", 0) != case.get("expected_exit", 0)
                or source_commit is not None and name in {"build", "portable", "package"}
                and receipt.get("source_commit") != source_commit
                or not set(case.get("after", [])) <= valid):
            continue
        if receipt.get("prior") != _prior_receipts(case, worker):
            continue
        for path, expected in {**receipt["inputs"], **receipt["outputs"]}.items():
            if path not in hashes:
                hashes[path] = (candidate_fingerprints(root, [path]) or {}).get(path)
            if hashes[path] != expected:
                break
        else:
            valid.add(name)
    return valid


def before_command(runtime, worker, args, *, command_scope=None, allow_unplanned=False):
    binding = worker.dispatch_preflight or {}
    cases = binding.get("acceptance_cases") or []
    invocation = {"command": args.get("command")} if allow_unplanned else args
    if (match_scoped_command(planned_commands(cases), invocation) is None
            or command_scope and match_scoped_command(command_scope, invocation) is None):
        if allow_unplanned:
            return None, ""
        available = [{"name": c["name"], "command": c["command"]} for c in cases]
        return None, ("签收命令不在开工清单中；请选本实例已绑定的命令并原样传数组："
                      + json.dumps(available, ensure_ascii=False))
    case = next(item for item in cases if item["command"] == args["command"])
    root = worker_root(worker, runtime.workspace)
    if allow_unplanned and (problem := formal_command_options_problem(args, binding, root)):
        return None, problem
    absent = []
    for path in case["inputs"]:
        if runtime.guard and (problem := runtime.guard("read", json.dumps({"path": path}), worker.scope)):
            return None, problem
        try:
            target = (root / path).resolve()
            ready = target.is_relative_to(root) and target.is_file()
        except (ValueError, OSError, RuntimeError):
            ready = False
        if not ready:
            absent.append(path)
    if absent:
        return None, "前置文件尚未就绪：" + "、".join(absent)
    command = ScopedCommand(tuple(case["command"]), tuple((p, None) for p in case.get("outputs", [])))
    if output_problem := command_output_problem(root, command, runtime.guard, worker.scope):
        return None, output_problem[1]
    current_commit = opted_workbench_head(runtime, worker, root)
    if (approved := (worker.dispatch_preflight or {}).get("acceptance_commit")) and approved != current_commit:
        return None, "命令计划绑定的候选提交已变化，请由原派发方确认新提交和命令清单后续派。"
    valid = _valid_cases(cases, worker, root, case["name"], source_commit=current_commit)
    missing = [dep for dep in case.get("after", []) if dep not in valid]
    if missing:
        return None, "等待前置签收：" + "、".join(missing)
    if case["name"] in valid:
        return None, f"已复用 {case['name']} 的通过回执，输入与产物哈希一致"
    inputs = candidate_fingerprints(root, case["inputs"])
    if inputs is None:
        return None, "前置文件缺失或无法核验：" + "、".join(case["inputs"])
    previous = worker.acceptance_receipts.get(case["name"], {})
    prior = _prior_receipts(case, worker)
    if (previous.get("failed_delivery") == worker.delivery and previous.get("inputs") == inputs and previous.get("prior") == prior
            and (current_commit is None or previous.get("failed_source_commit") == current_commit)
            and previous.get("outputs") == candidate_fingerprints(root, case.get("outputs", []))):
        return None, "本轮该命令已失败且声明的输入和产物未变。先修复输入或处理其他项；外部条件恢复后可由上级续派复验。"
    worker.acceptance_receipts.pop(case["name"], None)
    return (case, inputs, prior, command_output_state(root, case)), ""


def _observed_timeout(runtime, worker, call_event, result):
    # A timeout has no shell exit header. Confirm the host witness for this
    # exact call instead of accepting a line printed by the command itself.
    if "\n@@COMMAND_OBSERVATIONS " not in result:
        return False
    return any(
        event.get("delivery") == worker.delivery and event.get("call_ts") == call_event["ts"]
        and event.get("tool_call_id") == call_event.get("tool_call_id")
        and any(row.get("source") == "command" and row.get("status") == "timeout"
                for row in event.get("observations", ()))
        for event in runtime.log.query(type="command_observations", worker_id=worker.id)
    )


def finish_command(runtime, worker, pending, result, call_event, execution=None):
    case, inputs, prior, before = pending
    receipt = shell_receipt(case["command"], {"result": result})
    root = worker_root(worker, runtime.workspace)
    outputs = candidate_fingerprints(root, case.get("outputs", []))
    after = command_output_state(root, case)
    expected_exit = case.get("expected_exit", 0)
    outcome_matches = command_outcome(case, receipt, execution)["passed"]
    inputs_changed = candidate_fingerprints(root, case["inputs"]) != inputs
    unchanged = [path for path in before if after[path] == before[path]]
    captured = execution or {}
    accepted = captured.get("accepted")
    inspected = captured.get("inspected") or {}
    observed = captured.get("outputs") or {}
    try:
        inspected_agrees = not inspected or (accepted and all(
            (outputs or {}).get((accepted.checkout / path).relative_to(root).as_posix()) == digest
            and observed.get(path, {}).get("state") == "file" and observed.get(path, {}).get("sha256") == digest
            for path, digest in inspected.items()
        ))
    except ValueError:
        inspected_agrees = False

    def record_failure(reason):
        worker.acceptance_receipts[case["name"]] = {"failed_delivery": worker.delivery, "inputs": inputs,
                                                  "outputs": outputs, "prior": prior}
        if accepted:
            worker.acceptance_receipts[case["name"]]["failed_source_commit"] = accepted.source_commit
        if reason is not None:
            runtime.log.append("acceptance_case_failed", worker_id=worker.id, delivery=worker.delivery,
                               case=case["name"], reason=reason, inputs=inputs, outputs=outputs or {},
                               exit_code=receipt["exitCode"] if receipt else None, expected_exit=expected_exit,
                               tool_call_id=call_event.get("tool_call_id"), call_ts=call_event["ts"],
                               **({"source_commit": accepted.source_commit} if accepted else {}))

    if not outcome_matches:
        reason = None
        if receipt:
            reason = "exit_mismatch" if receipt["exitCode"] != expected_exit else "diagnostic_mismatch"
        elif _observed_timeout(runtime, worker, call_event, result):
            reason = "timeout"
        record_failure(reason)
        if receipt and expected_exit:
            return result + f"\n负测未通过：应退出 {expected_exit} 且包含冻结的预期诊断。"
        return result
    failures = []
    if inputs_changed:
        failures.append(("inputs_changed", "冻结输入已变化"))
    if outputs is None:
        missing = [path for path, state in after.items() if state is None]
        failures.append(("outputs_unavailable", "产物缺失或不是普通文件：" + "、".join(missing or after)))
    untouched = [path for path in unchanged if after[path] is not None]
    if untouched:
        failures.append(("outputs_unchanged", "未观测到本次生成：" + "、".join(untouched)))
    if not inspected_agrees:
        failures.append(("inspector_mismatch", "已核验安装器与本命令输出哈希不一致"))
    if failures:
        record_failure(failures[0][0])
        return result + "\n签收未通过：" + "。".join(detail for _, detail in failures)
    provenance = {}
    if accepted and outputs is not None:
        try:
            if clean_workbench_head(runtime.worktree_factory, accepted.checkout) == accepted.source_commit:
                provenance = {"source_commit": accepted.source_commit, "created": {
                    path: digest for path, digest in outputs.items()
                    if captured.get("generated", {}).get((root / path).relative_to(accepted.checkout).as_posix()) == digest
                }}
        except (OSError, RuntimeError, ValueError, SubprocessError):
            pass
    if accepted and not provenance:
        record_failure("source_changed")
        if inspected:
            return result + "\n签收未通过：安装器生成期间本轮源码提交已变化。"
        return result + "\n签收未通过：命令执行期间本轮源码提交已变化或无法核对。"
    worker.acceptance_receipts[case["name"]] = {"ok": True, "inputs": inputs, "outputs": outputs, "prior": prior,
                                               "delivery": worker.delivery, "call_ts": call_event["ts"],
                                               "exit_code": receipt["exitCode"], **provenance}
    runtime.log.append("acceptance_case_passed", worker_id=worker.id, delivery=worker.delivery,
                       case=case["name"], inputs=inputs, outputs=outputs,
                       exit_code=receipt["exitCode"], expected_exit=expected_exit,
                       tool_call_id=call_event.get("tool_call_id"), call_ts=call_event["ts"], **provenance)
    return result


def signoff_problem(runtime, worker, template, *, record=True, captures=None):
    if problem := stale_integration_notice(runtime, worker):
        return "错误：" + problem
    if problem := review_candidate_problem(worker, worker_root(worker, runtime.workspace)):
        if record:
            runtime.log.append("report_rejected", worker_id=worker.id, reason="candidate_changed", error=problem)
        return problem
    if template.dispatch_acceptance != "commands":
        if problem := required_image_problem(runtime, worker, captures):
            if record:
                runtime.log.append("report_rejected", worker_id=worker.id, reason="required_image", error=problem)
            return "错误：" + problem
        return None
    cases = (worker.dispatch_preflight or {}).get("acceptance_cases", [])
    if not cases:
        if worker.parent_id is None and "owner:build" in template.owner_stages:
            return None
        return "错误：缺少开工签收计划"
    root = worker_root(worker, runtime.workspace)
    commit = opted_workbench_head(runtime, worker, root)
    if (approved := (worker.dispatch_preflight or {}).get("acceptance_commit")) and approved != commit:
        return "错误：交付命令绑定的候选已变化，请先针对当前提交重新冻结并验证。"
    valid = _valid_cases(cases, worker, root, source_commit=commit)
    missing = [case["name"] for case in cases if case["name"] not in valid]
    if missing:
        if record:
            runtime.log.append("report_rejected", worker_id=worker.id, reason="acceptance_cases", missing=missing)
        return "错误：缺当前候选的签收回执：" + "、".join(missing)
    return None
