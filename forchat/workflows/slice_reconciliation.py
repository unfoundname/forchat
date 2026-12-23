"""Reconcile reported slice revisions with the candidate before integration checks."""
from subprocess import SubprocessError

from ..worktree import git_at
from .delivery.delivery_records import INTEGRATION_GAP, integration_tip
from .dispatch_acceptance import signoff_problem
from .dispatch_paths import registered_slice
from .requirement_recheck import rechecked_work
from .verification_output import tracked_input_problem
from .workflow_gates import deferred_acceptance

RESOLVED_DECISIONS = frozenset({"integrated", "excluded"})


def capture(factory, project, binding, report, checks, scope=None, *, position=None):
    checkout = project / binding["slice_checkout"]
    check = checks[-1] if checks else {}
    states = {c.get("name") or c["script"]: "unverified" for c in (scope or {}).get("checks", [])}
    for event in checks:
        failed = event.get("failed_checks", [])
        for name in event.get("check_names", []):
            states[name] = "passed" if event.get("passed") else "unverified"
        states.update({name: "failed" for name in failed})
    states.update({name: case["status"] for name, case in report.case_results.items()})
    result = {"base": binding["slice_base"], "checkout": binding["slice_checkout"],
              "origin_checkout": binding.get("origin_checkout"), "origin_branch": binding.get("origin_branch"),
              "last_check_status": "unverified" if not check else "passed" if check.get("passed") else "failed",
              "last_check_scoped": bool(check.get("scoped")), "check_states": states,
              "failed_checks": [name for name,status in states.items() if status=="failed"], "check_detail": check.get("detail", ""),
              "unresolved": list(report.unresolved)}
    try:
        factory.validate_bound(str(checkout.relative_to(factory.target_root)), checkout)
        head, branch = position or factory.position(checkout)
        result.update(head=head, branch=branch)
    except (OSError, RuntimeError, ValueError, SubprocessError) as exc:
        result["error"] = str(exc)
    return result


def record_revision(runtime, worker, report):
    binding = worker.dispatch_preflight or {}
    if runtime.worktree_factory and binding.get("slice_checkout"):
        checks = [e for e in runtime.log.query(type="checks_result", worker_id=worker.id)
                  if e.get("delivery", 1) == worker.delivery]
        report.slice_revision = capture(runtime.worktree_factory, runtime.workspace.root, binding, report, checks,
                                        getattr(worker, "check_scope", None))


def reconcile(factory, target_head, owner, revision, exclusions, *, merged_position=None):
    row = dict(revision, owner=owner, target=target_head)
    head = revision.get("head")
    if revision.get("error") or not head:
        return dict(row, decision="return_to_owner", reason=revision.get("error") or "缺少可核验的切片 HEAD")
    if not factory.contains(revision["base"], head):
        return dict(row, decision="return_to_owner", reason="当前工作树不含派工基准，请原负责人核对分支")
    reported = revision.get("reported_head")
    if reported and reported != head and not factory.contains(reported, head) and not factory.contains(reported, target_head):
        return dict(row, decision="return_to_owner", reason="报告提交已离开切片历史，整合候选也未包含")
    if merged_position == (head, revision.get("branch")) or factory.contains(head, target_head):
        return dict(row, decision="integrated", reason="Git 祖先检查通过")
    for item in exclusions:
        if (item.get("owner"), item.get("head"), item.get("target")) == (owner, head, target_head):
            reason = item.get("reason")
            if isinstance(reason, str) and reason.strip():
                return dict(row, decision="excluded", reason=reason.strip())
    if revision.get("verdict") == "PASS" and reported == head:
        return dict(row, decision="needs_merge", reason="原负责人已签收这个提交。请整合负责人合入该精确提交后复验。")
    return dict(row, decision="return_to_owner", reason="当前提交未进入整合候选")


def before_integration(runtime, worker, exclusions=(), *, verified=None, incremental_commit=None, setup_only=False):
    try:
        return _before_integration(runtime, worker, exclusions, verified, incremental_commit, setup_only)
    except (OSError, RuntimeError, ValueError, SubprocessError) as exc:
        return f"无法完成整合对账：{exc}"


def _delivery_candidate(runtime, worker):
    project = runtime.workspace.root
    checkout = (worker.dispatch_preflight or {}).get("slice_checkout")
    return registered_slice(runtime.worktree_factory, project, checkout) if checkout else project


def _retirable_delivery(runtime, worker, child):
    binding = (getattr(child, "dispatch_preflight", None) or {})
    return (runtime.wf.name == "heavy" and worker.template == "delivery_lead" and child is not None
            and child.parent_id == worker.id and child.template == "workbench"
            and binding.get("acceptance_owner") not in ("owner:build", "owner:environment")
            and child.status == "failed" and child.report and child.report.verdict != "PASS")


def _replacement_problem(runtime, worker, replacement, target_head):
    if (not replacement or replacement.parent_id != worker.id
            or replacement.template != "workbench" or replacement.status != "done"
            or (replacement.dispatch_preflight or {}).get("acceptance_owner") != "owner:build"
            or not replacement.report or replacement.report.verdict != "PASS"):
        return "替代证据必须来自已通过的原构建和打包负责人 owner:build"
    template = runtime.wf.workers[replacement.template]
    published = replacement.report.stage_receipts
    if (template.dispatch_acceptance != "commands" or not {"build", "verify"} <= published.keys()
            or any(replacement.acceptance_receipts.get(name) != receipt for name, receipt in published.items())):
        return "替代负责人未提交当前构建和验证回执"
    if problem := signoff_problem(runtime, replacement, template, record=False):
        return problem
    commit = replacement.report.slice_revision.get("head") or replacement.report.source_commit
    checkout = _delivery_candidate(runtime, replacement)
    factory = runtime.worktree_factory
    if (not commit or factory.revision(checkout) != commit
            or git_at(checkout, "diff", "--quiet", "--no-ext-diff", commit, target_head, "--", timeout=15).returncode):
        return "替代回执须来自与当前整合候选完全相同的 Git 文件树"
    return ""


def _record_supersessions(runtime, worker, exclusions, target_head):
    if not exclusions:
        return
    factory, project = runtime.worktree_factory, runtime.workspace.root
    prior = runtime.log.query(type="delivery_scope_superseded", worker_id=worker.id)
    prepared = []
    checked = {}
    for item in exclusions:
        owner, replacement_id = item.get("owner"), item["superseded_by"]
        if not all(isinstance(value, str) and value.strip() for value in (owner, replacement_id, item.get("reason"))):
            raise ValueError("退役辅助任务须填写旧实例、替代实例和理由")
        child, replacement = runtime.workers.get(owner), runtime.workers.get(replacement_id)
        if not _retirable_delivery(runtime, worker, child):
            raise ValueError(f"{owner} 无法退役：只能由工程统筹退役其已失败的辅助 Workbench")
        if replacement_id not in checked:
            checked[replacement_id] = _replacement_problem(runtime, worker, replacement, target_head)
        if problem := checked[replacement_id]:
            raise ValueError(f"{owner} 无法退役：{problem}")
        checkout = registered_slice(factory, project, (child.dispatch_preflight or {})["slice_checkout"])
        head = factory.revision(checkout)
        if (item.get("head"), item.get("target")) != (head, target_head):
            raise ValueError(f"{owner} 的退役决定须绑定当前原工作树 HEAD 与整合提交")
        prepared.append({"owner": owner, "head": head, "target": target_head, "delivery": child.delivery,
                         "replacement": replacement_id, "replacement_delivery": replacement.delivery,
                         "reason": item["reason"].strip()})
    for binding in prepared:
        if not any(all(row.get(key) == value for key, value in binding.items()) for row in prior):
            runtime.log.append("delivery_scope_superseded", worker_id=worker.id, **binding)


def replaced_work(runtime):
    """Only an explicit same-scope transfer retires a previous assignment."""
    result = set()
    for current in list(runtime.workers.values()):
        binding = current.dispatch_preflight or {}
        old = runtime.workers.get(binding.get("replaces"))
        if (not old or old is current or not current.parent_id or old.parent_id != current.parent_id
                or current.template != old.template or current.scope != old.scope
                or old.status not in ("killed","failed","interrupted")):
            continue
        previous = old.dispatch_preflight or {}
        if all(binding.get(k) == previous.get(k) for k in ("work_id","slice_checkout","slice_branch","acceptance_cases")):
            result.add(old.id)
    return result


def superseded_deliveries(runtime, worker):
    if runtime.wf.workers[worker.template].dispatch_acceptance == "requirement":
        return replaced_work(runtime) | rechecked_work(runtime, worker)
    if worker.template != "delivery_lead" or not runtime.worktree_factory:
        return set()
    events = runtime.log.query(type="delivery_scope_superseded", worker_id=worker.id)
    if not events:
        return set()
    try:
        factory = runtime.worktree_factory
        candidate = factory.revision(_delivery_candidate(runtime, worker))
        retired = set()
        checked = {}
        for row in events:
            replacement_id = row["replacement"]
            child, replacement = runtime.workers.get(row["owner"]), runtime.workers.get(replacement_id)
            if (row["target"] != candidate or not _retirable_delivery(runtime, worker, child)
                    or child.delivery != row["delivery"] or not replacement
                    or replacement.delivery != row["replacement_delivery"]
                    or factory.revision(_delivery_candidate(runtime, child)) != row["head"]):
                continue
            if replacement_id not in checked:
                checked[replacement_id] = _replacement_problem(runtime, worker, replacement, candidate)
            if not checked[replacement_id]:
                retired.add(child.id)
        return retired
    except (OSError, RuntimeError, ValueError, SubprocessError):
        return set()


def _before_integration(runtime, worker, exclusions, verified, incremental_commit, setup_only):
    factory = runtime.worktree_factory
    if factory is None:
        return ""
    project = getattr(runtime.workspace, "root", None)
    origin = (getattr(worker, "dispatch_preflight", None) or {}).get("integration_base")
    if origin and exclusions:
        return "主需求须整合每个子需求的有效提交。请给原负责人续派修正，不能从本轮排除。"
    pending = []
    target_head = None
    merged = {}
    prior: list[dict] = []
    decisions = []
    recorded = set()
    supersessions = [item for item in exclusions if "superseded_by" in item]
    if supersessions:
        _record_supersessions(runtime, worker, supersessions, factory.revision(_delivery_candidate(runtime, worker)))
    replaced = replaced_work(runtime)
    # During a build with an active owner only that owner can collect its
    # children. Final checks and sign-off still examine every revision.
    direct_only = worker.parent_id is not None or (origin and incremental_commit)
    for child in list(runtime.workers.values()):
        if child.id in replaced:
            continue
        if child.id == worker.id or (direct_only and child.parent_id != worker.id):
            continue
        binding = child.dispatch_preflight or {}
        if not binding.get("slice_checkout"):
            continue
        if project is None:
            return "整合前缺少原工作树绑定的项目工作区，无法核对切片提交。"
        if child.report is None:
            if child.delivery > 1 and any(e["owner"] == child.id for e in
                                          runtime.log.query(type="slice_repair_routed", worker_id=worker.id)):
                pending.append(f"{child.id} 尚未交回返修提交")
            continue
        if target_head is None:
            target = project / ((worker.dispatch_preflight or {}).get("slice_checkout") or ".")
            target_head = factory.revision(target)
            if origin:
                merged = factory.merged_positions(target_head)
            prior = runtime.log.query(type="slice_repair_routed")
            decisions = runtime.log.query(type="slice_excluded", worker_id=worker.id)
            recorded = {(e["owner"], e.get("head"), e["target"], e["decision"])
                        for e in runtime.log.query(type="slice_reconciled", worker_id=worker.id)}
        position = merged.get(project / binding["slice_checkout"])
        revision = capture(factory, project, binding, child.report, [], position=position)
        revision["reported_head"] = child.report.slice_revision.get("head") or child.report.source_commit
        revision["verdict"] = child.report.verdict
        row = reconcile(factory, target_head, child.id, revision, [*decisions, *exclusions], merged_position=position)
        if verified is not None and row["decision"] == "integrated":
            verified[child.id] = (target_head, row["head"])
        identity = (child.id, row.get("head"), target_head, row["decision"])
        if identity not in recorded:
            runtime.log.append("slice_reconciled", worker_id=worker.id, owner=child.id,
                               base=row["base"], head=row.get("head"), branch=row.get("branch"),
                               target=target_head, decision=row["decision"], reason=row["reason"])
        if row["decision"] == "excluded" and not any(
                e["head"] == row["head"] and e["owner"] == child.id and e["target"] == target_head for e in decisions):
            runtime.log.append("slice_excluded", worker_id=worker.id, owner=child.id, target=target_head,
                               head=row["head"], reason=row["reason"])
        if row["decision"] in RESOLVED_DECISIONS:
            continue
        if setup_only and origin and incremental_commit and row["decision"] == "needs_merge":
            # A sibling can finish after wait announced the locked install. Its
            # unmerged files cannot affect setup on this exact verified tip.
            continue
        detail = f"{child.id} 从 {row['base']} 派生，{row.get('branch')} @ {row.get('head')}：{row['reason']}"
        if row["decision"] == "return_to_owner":
            if not any(e.get("owner")==child.id and e.get("head")==row.get("head") and
                       e.get("target")==target_head for e in prior):
                message = (f"{detail}。来源工作树 {row.get('origin_checkout')}，来源分支 {row.get('origin_branch')}。"
                           f"请在 {row['checkout']} 核对分支、基准和 HEAD，回报差异、未过检查与建议合入的提交。"
                           f"整合目标 {target_head}。")
                if runtime.post_message(child.id, message, sender=worker.id, after_delivery=child.delivery):
                    runtime.log.append("slice_repair_routed", worker_id=worker.id, owner=child.id,
                                       head=row.get("head"), target=target_head)
        pending.append(detail)
    if pending:
        if origin or deferred_acceptance(getattr(runtime, "wf", None)):
            return ("整合前请用 wait 合入直属需求，未合入的下级提交由其直属负责人先行合并：" + "；".join(pending))
        return "整合前先核对回执并合入。若 run_checks 工具声明了 slice_exclusions，可在该检查中提交排除理由。report 不接收此字段。" + "；".join(pending)
    if origin:
        expected = integration_tip(runtime, worker)
        if not expected:
            return INTEGRATION_GAP
        if incremental_commit and incremental_commit != expected:
            return "交付命令对应的提交已变化，请核对本轮整合结果。"
        if project and (problem := tracked_input_problem(project)):
            return problem
        if not project or factory.revision(project) != expected:
            return ("整合目录存在未签收的提交。主控只运行已有命令，"
                    "产品和测试代码由原负责人提交并通过 wait 合入。")
    return ""
