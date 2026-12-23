"""Resolve one batch and its parent's observable outcomes before allocating worktrees."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from ..atomic_file import native_child
from ..primitives.runtime_images import validate_image_path
from ..primitives.workspace import load_pinned_json, worker_root
from .board_dispatch import operation as publish_board
from .board_dispatch import use_board
from .candidate_verification import (
    preparation_request,
    single_probe,
    verification_request,
    verification_run,
)
from .dispatch_acceptance import prepare_cases
from .dispatch_commits import checkpoint_for_batch
from .dispatch_inventory import unpublished_inputs
from .runtime_acceptance import omit_empty_annotations
from .workflow_gates import deferred_acceptance


def dispatch_preflight_view(worker, workspace, *, show_checks: bool = True) -> dict | None:
    """Describe validated paths without assuming that outputs stayed absent while queued."""
    preflight = getattr(worker, "dispatch_preflight", None)
    if not isinstance(preflight, dict) or (
        worker.delivery != 1 and not preflight.get("report_required_outputs") and not preflight.get("acceptance_cases")
    ):
        return None
    root = worker_root(worker, workspace)
    if str(root) != preflight.get("workspace"):
        return None
    view: dict = {}
    if preflight.get("slice_checkout"):
        view.update(slice_checkout=preflight["slice_checkout"], slice_base=preflight["slice_base"])
    if "review_candidate" in preflight:
        view["review_candidate"] = preflight["review_candidate"]
    if worker.delivery == 1 and preflight.get("review_checkout_commit"):
        view["review_checkout_commit"] = preflight["review_checkout_commit"]
        if "review_checkout_changes" in preflight:
            view["review_checkout_changes"] = preflight["review_checkout_changes"]
    if preflight.get("acceptance_cases"):
        view["acceptance_cases"] = preflight["acceptance_cases"]
    if preflight.get("work_id"):
        view["work_id"] = preflight["work_id"]
    if preflight.get("replaces"):
        view.update(replaces=preflight["replaces"], adopted=preflight.get("adopted", []))
    if preflight.get("browser_dispatch"):
        view["browser_dispatch"] = preflight["browser_dispatch"]
    if worker.delivery == 1 and preflight.get("inputs"):
        view["inputs"] = preflight["inputs"]
    if preflight.get("outputs"):
        outputs = {}
        for path in preflight["outputs"]:
            try:
                target = native_child(root, path)
                state = "unavailable"
                if target is not None:
                    if target.is_file():
                        state = "present"
                    elif not target.exists():
                        state = "missing"
            except (OSError, RuntimeError, ValueError):
                state = "unavailable"
            outputs[path] = state
        view["outputs"] = outputs
    if preflight.get("report_required_outputs"):
        view["report_required_outputs"] = True
    if preflight.get("require_output_changes"):
        view["require_output_changes"] = True
    if worker.delivery == 1 and preflight.get("checks"):
        view["checks_authorized"] = True
        if show_checks:
            view["checks"] = preflight["checks"]
    if worker.delivery == 1 and preflight.get("check_receipt"):
        view["check_receipt"] = preflight["check_receipt"]
    return view


def _children(runtime, worker, template, args):
    if "manifest" not in args:
        items = args.get("children")
        if not isinstance(items, list) or not items:
            raise ValueError("spawn_batch.children 必须是非空数组")
        return items
    if "children" in args:
        raise ValueError("spawn_batch 只接受 children 或 manifest 中的一项")
    if "read" not in template.tools or "read" not in runtime.external:
        raise ValueError("使用派发计划需要 read 文件授权")
    try:
        items, path, digest = load_pinned_json(
            worker_root(worker, runtime.workspace), args["manifest"], runtime.guard, worker.scope,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"spawn_batch.manifest：{exc}") from exc
    if not isinstance(items, list) or not items:
        raise ValueError("派发计划必须包含非空 JSON 子项数组")
    runtime.log.append("spawn_batch_manifest", worker_id=worker.id, path=path, sha256=digest,
                       children=len(items))
    return items


def _distinct_images(cases, inherited=()):
    """One screenshot per state. Keep inherited paths, disambiguate local collisions."""
    resolved, used = list(cases), set()
    images = [i for i, c in enumerate(cases) if isinstance(c, dict) and "required_image" in c]
    for i in sorted(images, key=lambda i: i not in inherited):
        case = cases[i]
        validate_image_path(case["required_image"])
        path = Path(case["required_image"])
        actual = path
        suffix = 1
        while actual in used:
            suffix += 1
            actual = path.with_name(f"{path.stem}-{suffix}.png")
        used.add(actual)
        if actual != path:
            resolved[i] = {**case, "required_image": actual.as_posix()}
    return resolved


def resolve_assignment(args, worker, plan, *, deferred=False):
    """Resolve one child's case names without holding back its independent siblings."""
    cases = args.get("acceptance_cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("请给每项子需求填写 acceptance_cases，可引用本层的验收项名称")
    known = {item["name"]: item for item in (plan or worker.dispatch_preflight or {}).get("acceptance_cases", [])}
    result: list[dict] = []
    inherited: set[int] = set()
    for case in cases:
        if isinstance(case, str):
            if case not in known:
                raise ValueError(f"本层没有验收项 {case}。局部用例请完整填写 name、setup 和 expected")
            case = deepcopy(known[case])
            inherited.add(len(result))
        result.append(case)
    if deferred:
        result = _distinct_images(result, inherited)
    return {**args, "acceptance_cases": result}


def uncovered_cases(worker, owners):
    if worker.check_scope and (worker.dispatch_preflight or {}).get("integration_base"):
        # The coordinator already bound the remaining outcomes to integrated checks.
        # A repair commit is not a request to spawn another implementation.
        return []
    cases = (worker.dispatch_preflight or {}).get("acceptance_cases", [])
    assigned = {c["name"] for owner in owners
                for c in (owner.dispatch_preflight or {}).get("acceptance_cases", [])}
    return [case["name"] for case in cases if case["name"] not in assigned]


def pending_assignment_notice(runtime, worker, pending=None, *, public=False):
    """Surface unmatched outcomes once, preserving real parallel waits and case aliases."""
    if verification_run(worker) or runtime.scheduler.max_concurrent <= 1 or runtime._board.open_for(worker.id):
        return ""
    with runtime._lock:
        owners = [child for child in runtime.workers.values()
                  if child.parent_id == worker.id and (child.dispatch_preflight or {}).get("work_id")]
        if not owners or runtime._active_worker_count() >= runtime.max_workers:
            return ""
    if pending is not None and (len(owners) != 1 or owners[0].id not in pending or owners[0].delivery != 1):
        return ""
    cases = (worker.dispatch_preflight or {}).get("acceptance_cases", [])
    missing = uncovered_cases(worker, owners)
    if len(cases) < 2 or not missing:
        return ""
    if any(event.get("reason") == "partial_assignment"
           for event in runtime.log.query(type="fanout_nudge", worker_id=worker.id)):
        return ""
    contracts = [key for key, entry in (runtime.state.get("contracts") or {}).items()
                 if entry.get("status") == "frozen"]
    runtime.log.append("fanout_nudge", worker_id=worker.id, reason="partial_assignment",
                       owners=[o.id for o in owners], unmatched=missing, contracts=contracts)
    ready = "已有契约 " + "、".join(contracts) + "。" if contracts else ""
    dispatch, wait = ("dispatch", "wait") if public else ("spawn_batch", "wait_workers")
    return (f"已派任务继续在后台执行。{ready}主需求中尚未对应同名子项验收的结果有"
            + "、".join(missing) + f"。能用契约和最小夹具独立完成的结果现在用 {dispatch} 一起派出。"
            f"局部检查异名或已覆盖可继续 {wait}。确需已提交的文件时选 until='commit'，收到版本后立即续派。")


def _clean_case_annotations(item):
    if not isinstance(item, dict) or not isinstance(item.get("acceptance_cases"), list):
        return item
    cases = [omit_empty_annotations(case) for case in item["acceptance_cases"]]
    return {**item, "acceptance_cases": cases}


_LATE_FIELDS = {"required_checks", "check_scope", "required_check_receipt", "required_outputs",
                "report_required_outputs", "require_output_changes"}


def _goal(case):
    if isinstance(case, str) and case.strip():
        return {"name": case, "setup": "执行需求中描述的操作", "expected": case}
    if isinstance(case, dict) and "name" not in case and isinstance(case.get("expected"), str):
        return {**case, "name": case["expected"]}
    return case


def _assignment(item, implementations, known, *, public, workers):
    if not isinstance(item, dict):
        return item
    entry = dict(item)
    if implementations and "template" not in entry:
        # The first declared implementation is the default for existing clients.
        # A recheck keeps its original role, even for a specialist.
        ref = entry.get("recheck_of")
        original = workers.get(ref) if isinstance(ref, str) else None
        entry["template"] = (original.template if original and original.template in implementations
                             else implementations[0])
    if str(entry.get("template")) not in implementations:
        return entry
    if (public or "template" not in item) and isinstance(entry.get("acceptance_cases"), list):
        entry["acceptance_cases"] = [
            c if isinstance(c, str) and c in known else _goal(c) for c in entry["acceptance_cases"]]
    # Legacy requests can describe future files. They must never authorize an
    # invocation or a write at dispatch, even if a file already exists.
    for key in _LATE_FIELDS:
        entry.pop(key, None)
    task = entry.get("task")
    if isinstance(task, str) and task.strip() and "dedupe_key" not in entry:
        entry["dedupe_key"] = "work-" + sha256(task.strip().encode("utf8")).hexdigest()[:16]
    return entry


def _combined_goals(items):
    goals: dict[str, dict] = {}
    for item in items:
        cases = item.get("acceptance_cases")
        if not isinstance(cases, list):
            continue
        for case in cases:
            case = _goal(case)
            if not isinstance(case, dict) or not isinstance(case.get("name"), str):
                raise ValueError("每个主需求验收目标须有名称或可验证的文字描述")
            if goals.setdefault(case["name"], case) != case:
                raise ValueError(f"同名目标 {case['name']} 的预期不同，请单独填写主需求验收目标")
    return list(goals.values())


def shared_brief(runtime, worker, template, args, children):
    """One frozen brief for this batch, visible before the first child's initial prompt."""
    if "shared" not in args:
        return
    text = args["shared"]
    if not isinstance(text, str) or not text.strip():
        raise ValueError("shared 如有内容请填写一段共享约定，否则省略")
    if "write_contract" not in template.tools or not deferred_acceptance(runtime.wf):
        raise ValueError("当前模板没有发布共享约定的权限")
    if not any(isinstance(item, dict) and item.get("template") in template.can_spawn
               and runtime.wf.workers[item["template"]].implementation_worktree
               and str(item.get("task") or "").strip() and (item.get("acceptance_cases") or item.get("recheck_of"))
               for item in children):
        raise ValueError("shared 需要随实现需求一起交接")
    digest = sha256(text.strip().encode("utf8")).hexdigest()[:12]
    return {"key": f"{worker.id}-{digest}", "content":text.strip(), "status":"frozen"}


def publish_shared(runtime, worker, brief):
    """Publish under the scheduling lock once the first implementation is admitted."""
    existing = (runtime.state.get("contracts") or {}).get(brief["key"])
    if existing:
        if existing.get("content") != brief["content"] or existing.get("status") != "frozen":
            return "错误：本批共享约定已有更新，请核对已冻结的版本。"
        return None
    # This scope has already been validated by shared_brief. It travels with
    # the recipients, so no ancestor needs to interrupt a join to relay it.
    result = runtime._apply_contract(worker, brief["key"], brief["content"], [], "frozen", "",
                                     replace=False, notify_parent=False)
    return result if result.startswith("错误") else None


def preview_dispatch(runtime, worker, tpl, args, inventory=None):
    if not isinstance(args, dict):
        return "子项需要对象"
    reasons = []
    child = runtime.wf.workers.get(str(args.get("template", "")))
    if not args.get("paths") and getattr(child, "implementation_worktree", False):
        inventory = inventory or runtime.worktree_factory.input_inventory(worker_root(worker, runtime.workspace))
        if missing := unpublished_inputs(args, *inventory):
            reasons.append("必需输入尚未进入当前派工提交：" + "、".join(missing))
    result, ok = runtime._spawn_child(worker, tpl, args, preview=True)
    if not ok:
        reasons.append(result)
    return "；".join(reasons)


def dispatch_batch(runtime, worker, tpl, args, *, collect=False):
    try:
        children, parent_plan = prepare_batch(runtime, worker, tpl, args, public=collect)
        checkpoint = checkpoint_for_batch(runtime, worker, tpl, children, args)
        if ("shared" in args and deferred_acceptance(runtime.wf) and tpl.required_review
                and len(children) == 1 and isinstance(children[0], dict)
                and children[0].get("template") == tpl.required_review
                and isinstance(args["shared"], str) and isinstance(children[0].get("task"), str)
                and children[0]["task"].strip()):
            # A reviewer gets context, never a new contract or replacement goals.
            children = [{**children[0], "task": children[0]["task"] + "\n复核说明：" + args["shared"]}]
            brief = None
        else:
            brief = shared_brief(runtime, worker, tpl, args, children)
        if use_board(runtime,worker,tpl,args,children):
            return publish_board(runtime,worker,tpl,args,children,parent_plan,brief,checkpoint,collect)
    except ValueError as exc:
        return f"错误：{exc}"
    if runtime.wf.name == "heavy" and runtime.worktree_factory and worker.parent_id is None:
        problems = []
        inventory = runtime.worktree_factory.input_inventory(worker_root(worker, runtime.workspace))
        for index, item in enumerate(children, 1):
            problem = preview_dispatch(runtime, worker, tpl, item, inventory)
            if problem:
                problems.append(f"第 {index} 项：{problem}")
        if problems:
            return "spawn_batch 已提交 0 个：建树前预检失败\n" + "\n".join(problems)
    started: list[str] = []
    reused: list[str] = []
    bindings = []
    errors: list[str] = []
    for index, item in enumerate(children, 1):
        if not isinstance(item, dict):
            errors.append("child 不是对象")
            continue
        child_args = dict(item)
        child_args["wait"] = False
        with runtime._lock:
            known = set(runtime.workers)
        result, child_id = runtime._spawn_child(worker, tpl, child_args, parent_plan=parent_plan,
                                               brief=brief, checkpoint=checkpoint)
        if child_id is not None:
            (reused if child_id in known else started).append(child_id)
            if runtime.workers[child_id].dispatch_preflight and "slice_checkout" in runtime.workers[child_id].dispatch_preflight:
                bindings.append(result)
        else:
            errors.append(f"第 {index} 项：{result}")
    tool = "dispatch" if collect else "spawn_batch"
    lines = [f"{tool} 已提交 {len(started)} 个: {', '.join(started)}", *bindings]
    if tpl.coordination_only and parent_plan and len(started) > 1:
        if notice := pending_assignment_notice(runtime, worker, public=collect):
            lines.insert(1, notice)
    if parent_plan and (worker.dispatch_preflight or {}).get("acceptance_cases"):
        lines.append("主需求验收已固定：" + "、".join(c["name"] for c in parent_plan["acceptance_cases"])
                     + "。整合后 run_checks 只需绑定 check_scope。")
    if reused:
        lines.append("沿用原实例：" + ", ".join(dict.fromkeys(reused)))
    if errors:
        lines.append("失败: " + "; ".join(errors[:4]))
    if bool(args.get("wait", False)) and (started or reused):
        request = {"worker_ids": list(dict.fromkeys(started + reused))}
        if collect:
            from .model_tools import wait_args
            request = wait_args(runtime, worker, tpl, request)
        lines.append(runtime._tool_wait_workers(worker, tpl, request))
    return "\n".join(lines)


def prepare_batch(runtime, worker, template, args, *, public=False):
    prepare = (template.coordination_only and args.get("mode") == "verify"
               and "manifest" not in args and ("children" not in args or args["children"] == []))
    if prepare and not (args.get("acceptance_cases") or (worker.dispatch_preflight or {}).get("acceptance_cases")):
        raise ValueError("复验已有候选需在顶层 acceptance_cases 列出原始主需求的完整验收目标")
    children = [preparation_request()] if prepare else _children(runtime, worker, template, args)
    if getattr(template, "dispatch_acceptance", "") != "requirement":
        return children, None
    if runtime.wf.workers[runtime.wf.entry].coordination_only:
        args = _clean_case_annotations(args)
        children = [_clean_case_annotations(child) for child in children]
    existing = (worker.dispatch_preflight or {}).get("acceptance_cases")
    supplied = args.get("acceptance_cases")
    deferred = deferred_acceptance(runtime.wf)
    if (deferred and template.required_review and worker.checks_passed and existing
            and len(children) == 1 and isinstance(children[0],dict) and set(children[0]) == {"task"}
            and supplied is None):
        # A task-only handoff after integration has no new implementation goals.
        # Use the configured reviewer, still subject to the full readiness check.
        children = [{**children[0], "template":template.required_review}]
    if deferred and isinstance(supplied, list):
        supplied = _distinct_images([_goal(c) for c in supplied])
    if "acceptance_cases" in args:
        if not template.require_acceptance_plan:
            raise ValueError("本层沿用上级验收项。请把子项验收写在对应的 children 中")
        if existing and supplied != existing:
            raise ValueError("主需求验收项已在开工时固定，追加派工请省略批次的 acceptance_cases")
    assignments = [t for t in template.can_spawn if runtime.wf.workers[t].dispatch_acceptance == "requirement"]
    if deferred:
        top = existing or (supplied if isinstance(supplied, list) else [])
        known = {c["name"] for c in top if isinstance(c, dict) and isinstance(c.get("name"), str)}
        children = [_assignment(item, assignments, known, public=public, workers=runtime.workers) for item in children]
    verify = verification_request(runtime, worker, template, args, children, assignments)
    work = [item for item in children if isinstance(item, dict) and str(item.get("template")) in assignments]
    if not work:
        if supplied is not None:
            raise ValueError("主需求验收项应随首次实现派工提交")
        return children, None
    plan = None
    if template.require_acceptance_plan and not existing:
        if "acceptance_cases" not in args and deferred:
            supplied = _distinct_images(_combined_goals(work))
        elif "acceptance_cases" not in args and len(work) == 1 and len(children) == 1:
            supplied = work[0].get("acceptance_cases")
        if not supplied:
            raise ValueError("首次派发须提供主需求验收目标 acceptance_cases")
        root = worker_root(worker, runtime.workspace)
        plan = prepare_cases({"acceptance_cases": supplied}, "milestones", worker,
                             None, root, runtime.guard, worker.scope)
        plan["workspace"] = str(root)
        if len(children) == 1 and "acceptance_cases" not in work[0]:
            children = [{**work[0], "acceptance_cases": deepcopy(plan["acceptance_cases"])}]
        if verify:
            plan["verify_existing"] = True
            probe = single_probe([resolve_assignment(c, worker, plan, deferred=True) for c in children])
            assigned = probe["acceptance_cases"]
            if (any(case.get("required_image") for case in assigned)
                    and all(case in plan["acceptance_cases"] for case in assigned)):
                # Screens already owned by the coordinator and its independent
                # reviewer must not get repeated on every follow-up of the probe.
                probe.update(preparation_request())
                prepare = True
            if prepare:
                plan["preparation_only"] = True
            children = [probe]
    return children, plan


def integration_cases(template, worker, supplied):
    """Bind scripts later without dropping or weakening an earlier outcome."""
    if template.dispatch_acceptance != "requirement":
        return supplied
    original = (worker.dispatch_preflight or {}).get("acceptance_cases")
    if not original:
        if template.require_acceptance_plan:
            raise ValueError("先用 spawn_batch 派发子需求并固定主需求验收项")
        return supplied
    if supplied is None or supplied == original:
        return original
    if not template.require_acceptance_plan:
        raise ValueError("子需求须沿用派发时的验收项，首次 run_checks 只填 check_scope。")
    if not isinstance(supplied, list):
        raise ValueError("增补验收项须为数组")
    known = {case["name"]: case for case in original}
    additions = []
    for case in supplied:
        if not isinstance(case, dict) or not isinstance(case.get("name"), str):
            raise ValueError("增补验收项须有名称、触发条件和预期")
        if case["name"] in known:
            if case != known[case["name"]]:
                raise ValueError(f"不能修改已冻结的验收项 {case['name']}。整合时可追加新名称")
        else:
            additions.append(case)
    return [*original, *additions]
