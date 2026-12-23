"""Run partial, committed integration suites without signing a partial candidate."""

from dataclasses import dataclass
from pathlib import Path

from ..check_evidence import PREFIX, integration_observations
from ..check_specs import grouped_scope
from ..command_result import delivery_succeeded
from ..node_check_entries import locked_install
from ..primitives.check_receipt import report_state_names
from ..text import clip_text
from .candidate_verification import verification_run
from .delivery.delivery_commands import finish_delivery
from .delivery.delivery_offers import check_commands
from .delivery.delivery_records import reconcile_delivery_record
from .delivery.package_commands import package_invocation
from .delivery.workbench_evidence import clean_workbench_head
from .integration import covered_goals, integration_problem, observed_goals
from .merge_checks import _needs_install, _offers, _runtime_inputs, check_ready
from .slice_check_scope import (
    _check_tree,
    _require_committed_checks,
    _resolve_scope,
    validate_candidate_paths,
)


def _combined(previous, current):
    """Combine declarations, never reuse earlier observations as a final result."""
    scopes = [*previous, current]
    checks = [check for scope in scopes for check in scope["checks"]]
    merged = grouped_scope({**current, "checks": checks}, named_goals=True)
    for field in ("candidate_files", "baseline_files"):
        merged[field] = list(dict.fromkeys(p for scope in scopes for p in scope.get(field, [])))
    return merged


def pending_product_checks(runtime, worker, plan):
    """Point out uncovered goals while the project is still cheap to correct."""
    if (not runtime.wf.workers[worker.template].preflight_before_package or verification_run(worker)
            or plan.work_pending or not any(package_invocation(c.argv) for c in plan.producers_pending)):
        return ""
    names = report_state_names(worker)
    for _, scope in _offers(runtime, worker):
        names.difference_update(covered_goals(scope["checks"]))
    for event in runtime.log.query(type="integration_precheck", worker_id=worker.id):
        if (event.get("delivery") == worker.delivery and event.get("commit") == plan.commit
                and event.get("passed") and event.get("scope")):
            names.difference_update(covered_goals(event["scope"]["checks"]))
    if not names:
        return ""
    items = clip_text("、".join(sorted(names)), 650, "待核对项")
    return (f"出包前对照用户原始要求。以下目标未登记合入预检：{items}。先验证源码和预览中可操作的行为，"
            "可用 run_checks 提前检查部分目标。确实依赖发布物的留到验包。未登记不等于失败。")


def _producer_goals(runtime, worker, argv):
    """Tie an observation to the exact command previously tested by a direct owner."""
    targets: dict[str, dict[str, int]] = {}
    for child in list(runtime.workers.values()):
        report = child.report
        if child.parent_id != worker.id or not report or report.verdict != "PASS":
            continue
        proof = report.check_receipt or {}
        directory = (child.dispatch_preflight or {}).get("slice_checkout")
        if not directory or proof.get("delivery") != child.delivery or not report.integration_required:
            continue
        for check in proof.get("checks", []):
            try:
                script = Path(check["script"]).relative_to(directory).as_posix()
                cwd = Path(check.get("cwd", ".")).relative_to(directory).as_posix()
            except ValueError:
                continue
            normalized = {**check, "script": script, "cwd": cwd}
            if argv not in check_commands([normalized]):
                continue
            for goal in covered_goals([check]).intersection(report.integration_required):
                targets.setdefault(goal, {})[child.id] = child.delivery
    return targets


def command_preflight(runtime, worker, receipt, payload):
    """Return early feedback only. No guessed target, sign-off, automatic repair or synthetic exit."""
    template = runtime.wf.workers[worker.template]
    if (not template.preflight_before_package or verification_run(worker) or not delivery_succeeded(receipt)
            or receipt.get("observed_head") or not receipt.get("outputs") or receipt.get("record_argv")):
        return ""
    argv = tuple(receipt["argv"])
    if package_invocation(argv) or not (owners := _producer_goals(runtime, worker, argv)):
        return ""
    stdout = payload.get("stdout") if isinstance(payload, dict) else None
    if not isinstance(stdout, str):
        return ""
    names = sorted(owners)
    verified = integration_observations({"status": "pass", "returncode": 0, "stdout": stdout}, names)
    scope = {"checks": [{"script": " ".join(argv), "covers": names}]}
    gap = integration_problem(runtime, worker, template, scope, verified, partial=True)
    receipt["preflight"] = {"observed": sorted(verified), "missing": gap.get("failed_checks", []), "owners": owners}
    if gap:
        return "\n出包前缺少联调证据。构建已成功，保留生成物。可先用独立只读检查补验。\n" + gap["detail"]
    return ""


def settle_project_step(runtime, worker, plan, args, result, execution, originals, refresh, payload, record, call_id):
    """Persist the real tool result before scheduling any newly ready checks."""
    result, receipt = finish_delivery(runtime, plan, args, result, execution, originals, refresh)
    result += command_preflight(runtime, worker, receipt, payload)
    body = record("bash", result, delivery_command=receipt)
    note = reconcile_delivery_record(runtime, worker, call_id=call_id) if receipt.get("observed_head") else ""
    notes = [note] if note else []
    if (receipt["outputs"] or locked_install(receipt["argv"])) and delivery_succeeded(receipt):
        check_ready(runtime, worker, notes)
    return "\n".join([body, *notes])


@dataclass(frozen=True)
class PartialCheck:
    commit: str
    missing: tuple[str, ...]
    unknown: tuple[str, ...]
    pending: str

    def finish(self, runtime, worker, args, output, items):
        passed = output.startswith("验收总结果：PASS")
        if passed and runtime.worktree_factory.revision(runtime.workspace.root) != self.commit:
            return "错误：预检期间整合版本已变化，请在新候选复测。"
        if passed and (
            gap := integration_problem(
                runtime, worker, runtime.wf.workers[worker.template], args, observed_goals(items), partial=True
            )
        ):
            passed = False
            output = "验收总结果：FAIL\n" + gap["detail"] + "\n" + output.partition("\n")[2]
        runtime.log.append(
            "integration_precheck",
            worker_id=worker.id,
            delivery=worker.delivery,
            commit=self.commit,
            passed=passed,
            missing=list(self.missing),
            unknown=list(self.unknown),
            **({"scope": args} if passed and not self.unknown else {}),
        )
        lines = [s for s in output.splitlines() if not s.startswith(PREFIX)]
        note = "仅为当前提交的部分预检，未冻结范围、未签发。"
        if self.unknown:
            note += "主需求中未声明 " + "、".join(self.unknown) + "。请核对验收原名，整组重交。"
        if self.missing:
            note += "尚缺 " + "、".join(self.missing) + "。"
        if passed and not self.unknown:
            note += "同一提交可继续补检查，覆盖完整后主控会重新执行整组。"
            if runtime.wf.workers[worker.template].required_review:
                note += "仍须独验。"
        return "\n".join([*lines[:1], clip_text(note + self.pending, 1800), *lines[1:]])


def prepare_partial_check(runtime, worker, template, args, plan):
    """Recognize a proper subset of the current task, never an amendment to frozen checks."""
    if (
        not template.defer_acceptance
        or not template.coordination_only
        or not plan.commit
        or worker.parent_id
        or worker.check_scope
        or verification_run(worker)
        or not isinstance(args, dict)
        or set(args) != {"check_scope"}
    ):
        return args, None
    declared = args["check_scope"]
    if not isinstance(declared, dict) or not isinstance(declared.get("checks"), list):
        return args, None
    cases = (worker.dispatch_preflight or {}).get("acceptance_cases", [])
    required = {c["name"] for c in cases if not c.get("required_image")}
    asked = covered_goals(declared["checks"])
    if not required.intersection(asked) or not required - asked:
        return args, None
    directory, tree = _check_tree(runtime, worker)
    commit = clean_workbench_head(runtime.worktree_factory, tree)
    if not commit or commit != plan.commit:
        raise ValueError("预检只能在当前已合入且干净的整合提交运行。")
    scope = _resolve_scope(runtime, worker, template, declared, cases, directory, tree)
    _require_committed_checks(runtime.worktree_factory, tree, commit, scope)
    validate_candidate_paths(tree, scope)
    producers = {cmd.argv for cmd in plan.commands if cmd.outputs or cmd.preview}
    if producers.intersection(check_commands(scope["checks"])):
        raise ValueError("预检只接受只读检查。生成文件、预览和打包须按交付命令执行。")
    for check in scope["checks"]:
        if _needs_install(tree, check, plan.commands):
            raise ValueError("预检前先准备整合根依赖。" + plan.pending)
        ready, _, issue = _runtime_inputs(tree, {**scope, "checks": [check]}, plan)
        if issue:
            raise ValueError(issue)
        scope["candidate_files"] = ready["candidate_files"]
    unknown = asked - {c["name"] for c in cases}
    if not unknown:
        previous = [
            e["scope"]
            for e in runtime.log.query(type="integration_precheck", worker_id=worker.id)
            if e.get("scope")
            and e["delivery"] == worker.delivery
            and e["commit"] == commit
            and e["scope"].get("timeout_seconds") == scope.get("timeout_seconds")
        ]
        combined = _combined(previous, scope)
        asked = covered_goals(combined["checks"])
        if required <= asked and not plan.work_pending and not plan.pending:
            return {"check_scope": combined}, None
    return scope, PartialCheck(commit, tuple(sorted(required - asked)), tuple(sorted(unknown)), plan.pending)
