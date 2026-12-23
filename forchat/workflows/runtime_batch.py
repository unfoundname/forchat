"""Shared preflight and dispatch for single and batched children."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from subprocess import SubprocessError

from ..check_specs import check_key, check_scope_problem
from ..primitives.check_receipt import check_handoff_receipt
from ..primitives.runtime_launch import (
    dispatch_owner,
    dispatch_request_digest,
    first_turn_recovery,
    owner_key_problem,
    requirement_id,
)
from ..primitives.schema import text as contract_text
from ..primitives.types import WorkerInstance
from ..primitives.workspace import (
    check_declared_paths,
    dispatch_readings,
    effective_scope,
    scope_grant_problem,
    worker_root,
)
from ..secrets_runtime import redact_secrets
from ..text import clip_text
from .candidate_verification import existing_owner
from .definition import WorkerTemplate
from .delivery.release_notes import redundant_assignment
from .dispatch_acceptance import prepare_dispatch_cases
from .dispatch_inventory import check_declared_checks
from .dispatch_paths import assign_paths
from .dispatch_plan import dispatch_batch, preview_dispatch, publish_shared, resolve_assignment
from .page_check_routing import browser_owner_problem, route_page_checks
from .requirement_recheck import recheck_binding, recheck_key, recheck_request
from .runtime_host import WorkflowHost
from .slice_delivery import slice_binding
from .workflow_gates import deferred_acceptance, file_write_operations


class BatchMixin(WorkflowHost):
    additional_dispatch_check = None

    def _tool_spawn_batch(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict, *, collect=False) -> str:
        return dispatch_batch(self, worker, tpl, args, collect=collect)

    def _tool_spawn(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        if self.wf.name == "heavy" and self.worktree_factory and worker.parent_id is None:
            if problem := preview_dispatch(self, worker, tpl, args):
                return problem
        result, _ = self._spawn_child(worker, tpl, args)
        return result

    def _spawn_child(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict, *,
                     preview=False, parent_plan=None, brief=None, checkpoint=None, seat=None) -> tuple[str, str | None]:
        template = str(args.get("template", ""))
        try:
            task = contract_text(args.get("task"), "spawn.task")
        except ValueError as exc:
            self.log.append("spawn_rejected", worker_id=worker.id, reason="invalid_task")
            return f"错误：{exc}", None
        wait = bool(args.get("wait", False))
        fork_context = bool(args.get("fork_context", False))
        dedupe_key = str(args.get("dedupe_key") or "").strip() or f"{template}\n{task.strip()}"
        if getattr(self, "_hard_stopped", False):
            self.log.append("spawn_rejected", worker_id=worker.id, reason="budget_hard",
                            template=template)
            return "错误：预算硬上限已触发，不再接受新 worker", None

        if template not in tpl.can_spawn:
            self.log.append("spawn_rejected", worker_id=worker.id, reason="not_allowed",
                            template=template, allowed=tpl.can_spawn)
            if not template:
                return f"错误：spawn 缺少 template 字段。请从 {tpl.can_spawn or '无'} 选择实际执行本项的模板。", None
            return f"错误：{tpl.name} 不能派 {template}，允许的是 {tpl.can_spawn or '无'}", None

        if "model" in args:
            routes = getattr(self, "worker_models", None)
            choice = args["model"]
            if not isinstance(choice, str) or not routes or choice not in routes.routes:
                return "错误：模型不在本轮允许的列表中。省略 model 可使用模板默认值。", None
        if reused := existing_owner(self, worker, tpl, template):
            return reused
        project = worker_root(worker, self.workspace)
        child_tpl = self.wf.workers[template]
        if reason := redundant_assignment(self, worker, child_tpl, task):
            return "错误：" + reason, None
        work_id = None
        child_acceptance = getattr(child_tpl, "dispatch_acceptance", "")
        if child_acceptance == "requirement" and not seat:
            try:
                if not child_tpl.implementation_worktree or not self.worktree_factory or not self.shared_workspace:
                    raise ValueError("子需求需要已绑定的项目 Git 工作树。")
                args = recheck_request(self, worker, template, args)
                args = resolve_assignment(args, worker, parent_plan, deferred=deferred_acceptance(self.wf))
                recheck = recheck_binding(self, worker, template, args)
                if recheck:
                    args = {**args, "dedupe_key": recheck_key(self, worker, recheck, checkpoint)}
                work_id = requirement_id(worker, args)
                if work_id in self._board.cards and work_id not in self._board.owners:
                    raise ValueError("该需求在共享板待认领，不能再定向派发。")
            except ValueError as exc:
                self.log.append("spawn_rejected", worker_id=worker.id, template=template,
                                reason="invalid_requirement", detail=str(exc))
                return f"错误：{exc}", None
            dedupe_key = f"owner:{work_id}"
        if child_acceptance == "review" and getattr(tpl, "dispatch_acceptance", "") == "requirement":
            if problem := self._review_readiness(worker, tpl, template):
                return problem, None
            args = {"check_scope": worker.check_scope, **args}
        if child_tpl.one_per_parent and not child_tpl.owner_stages:
            dedupe_key = f"owner:{worker.id}:{template}"
            args = {**args, "dedupe_key": dedupe_key}
            if reused := self._reuse_child(worker, tpl, template, task, dedupe_key, preview, wait, args):
                return reused
        explicit_tree = bool(args.get("paths"))
        owner = (dedupe_key if child_tpl.one_per_parent
                 else dispatch_owner(child_tpl.owner_stages, args.get("acceptance_cases"), dedupe_key))
        if problem := browser_owner_problem(self, child_tpl, args.get("acceptance_cases")):
            self.log.append("spawn_rejected", worker_id=worker.id, template=template, reason="foreign_browser_owner")
            return f"错误：{problem}", None
        if owner != dedupe_key:
            dedupe_key = owner
            args = {**args, "dedupe_key": owner}
        if problem := owner_key_problem(self.wf, template, dedupe_key):
            self.log.append("spawn_rejected", worker_id=worker.id, template=template, reason="reserved_owner_key")
            return f"错误：{problem}", None
        if work_id or seat or (child_tpl.owner_stages and dedupe_key in child_tpl.owner_stages):
            with self._lock:
                existing_id = self._spawn_keys.get(dedupe_key)
                existing = self.workers.get(existing_id) if existing_id else None
                if (existing and existing.parent_id == worker.id and existing.status not in ("killed", "interrupted")
                        and (existing.template == template or
                             work_id and (existing.dispatch_preflight or {}).get("work_id") == work_id)):
                    if work_id and args["acceptance_cases"] != (existing.dispatch_preflight or {}).get("acceptance_cases"):
                        detail = f"需求 {work_id} 已由 {existing.id} 承担，原验收项与新请求不同。未覆盖原需求，请核对后续派。"
                        self.log.append("spawn_rejected", worker_id=worker.id, template=template,
                                        reason="changed_acceptance", detail=detail)
                        return f"错误：{detail}", None
                    self.log.append("spawn_deduplicated", worker_id=worker.id, existing=existing.id, key=dedupe_key)
                    if work_id:
                        return (f"需求 {work_id} 已由 {existing.id} 负责，沿用原验收项。"
                                f"返修用 send_worker，已交付时填 after_delivery={existing.delivery}。"), existing.id
                    return (f"职责 {dedupe_key} 已由 {existing.id} 负责，当前交付轮次 {existing.delivery}。"
                            "用 send_worker 向原编号交接差分；环境准备可在当前工作树直接调用 pnpm install。"), existing.id
                if (work_id or seat) and not preview and (reason := self._allocation_blocker(template, worker, worker.depth + 1)):
                    return f"错误：{reason}，未创建工作树。本层请接手余项或等已派任务释放名额。", None
        try:
            prepare_browser = getattr(self, "prepare_browser_dispatch", None)
            browser_dispatch = prepare_browser(worker, child_tpl, args, project) if prepare_browser else {}
            retained: list = []
            if preview and explicit_tree:
                slice_binding(self, child_tpl, project, args["paths"], args,
                              (worker.dispatch_preflight or {}).get("slice_checkout"), worker.check_scope, layout_only=True)
                explicit_tree = len(args["paths"]) == 1 and (project / args["paths"][0]).exists()
            args = assign_paths(args, self.worktree_factory, worker, project, child_tpl, dedupe_key, retained, preview,
                                base=checkpoint["head"] if checkpoint else None)
            if checkpoint:
                args = {**args, "from_commit": checkpoint["head"]}
        except (ValueError, TypeError, OSError, RuntimeError, SubprocessError) as exc:
            self.log.append("spawn_rejected", worker_id=worker.id, template=template, reason="slice_paths", detail=str(exc))
            return f"错误：{exc}", None
        raw_paths = args.get("paths", [])
        if (child_tpl.shared_check_script and child_tpl.dispatch_acceptance == "review"
                and worker.check_scope and "check_scope" not in args):
            args = {**args, "check_scope": worker.check_scope}
        requested_paths = child_tpl.scope if raw_paths == [] else raw_paths
        if problem := scope_grant_problem(project, requested_paths, worker.scope):
            self.log.append("spawn_rejected", worker_id=worker.id, reason="scope_grant",
                            template=template, requested=requested_paths, detail=problem)
            return f"错误：{problem}", None
        granted = list(raw_paths) or None

        shared = self.workspace is not None and self.shared_workspace and project == self.workspace.root.resolve()
        child_scope = effective_scope(granted, child_tpl.scope, worker.scope)
        fixed_scope = fixed_baseline = None
        if child_tpl.check_scope_source is not None:
            frozen = self._fixed_check_scopes.get(template, {})
            if not shared or "scope" not in frozen or "check_scope" in args or "required_checks" in args:
                problem = frozen.get("problem") or (
                    "实例不能覆盖工作流验收声明" if "check_scope" in args or "required_checks" in args
                    else "缺少共享工作区或运行启动时冻结的工作流验收声明"
                )
                self.log.append("spawn_rejected", worker_id=worker.id, reason="invalid_check_scope",
                                template=template, detail=problem)
                return f"错误：{template} 的工作流验收声明不可用：{problem}", None
            fixed_scope, fixed_baseline = frozen["scope"], frozen["baseline"]
        if child_tpl.require_dispatch_check_scope and not (fixed_scope or child_tpl.check_scope or args.get("check_scope")):
            problem = f"{template} 开工前需要 check_scope，填写可执行 checks 和本次要验的 candidate_files。"
            self.log.append("spawn_rejected", worker_id=worker.id, reason="invalid_check_scope", template=template, detail=problem)
            return f"错误：{problem}", None
        signature = dispatch_request_digest({**args, **browser_dispatch}, template, task, child_scope,
                                            fixed_scope or child_tpl.check_scope, fixed_baseline)
        recovery = first_turn_recovery(self, worker)
        previous = recovery.dispatches.get(dedupe_key) if recovery is not None else None
        if not preview and previous is not None and previous[1].get("dispatch_sha256") != signature:
            child_id = previous[0]
            self.log.append("spawn_rejected", worker_id=worker.id, template=template,
                            reason="prior_dispatch_conflict", detail=f"同一 key 的原派发为 {child_id}，本次输入不同")
            return f"错误：同一 key 的原派发为 {child_id}，本次输入不同；请先核对原派发。", None
        handoff = handoff_state = None
        if child_tpl.require_check_receipt and "required_check_receipt" not in args:
            self.log.append("spawn_rejected", worker_id=worker.id, reason="check_receipt_required",
                            template=template)
            return f"错误：{template} 开工需要有效的 required_check_receipt", None
        if "required_check_receipt" in args:
            request = args["required_check_receipt"]
            source_id = request.get("worker_id") if isinstance(request, dict) else None
            with self._lock:
                source = self.workers.get(source_id) if isinstance(source_id, str) else None
                handoff, problem = check_handoff_receipt(
                    project if shared else None, source, request,
                    expected_baseline=fixed_baseline, expected_scope=fixed_scope,
                    followup_pending=source is not None and source.id in self._followups,
                )
                if handoff and source and source.check_receipt:
                    handoff_state = source.check_receipt.state()
            if problem:
                self.log.append("spawn_rejected", worker_id=worker.id, reason="check_receipt_unavailable",
                                template=template, source_worker_id=source_id, detail=problem)
                return f"错误：{template} 的验收回执不可用：{problem}", None
            requested_inputs = args.get("required_inputs", [])
            if isinstance(requested_inputs, list):
                pins = [{"path": name, "sha256": digest} for name, digest in handoff["candidate_files"].items()]
                args = {**args, "required_inputs": [*requested_inputs, *pins]}
        declared_scope = args.get("check_scope")
        if "check_scope" in args:
            problem = check_scope_problem(declared_scope)
            if child_tpl.check_scope is not None:
                problem = "实例不能覆盖模板已经声明的 check_scope"
            if problem:
                self.log.append("spawn_rejected", worker_id=worker.id, reason="invalid_check_scope",
                                template=template, detail=problem)
                return f"错误：{problem}", None
        # A private child workspace may only be assembled after allocation.
        check_scope = (fixed_scope if child_tpl.require_checks else None) or declared_scope or (
            child_tpl.check_scope if shared else None
        )
        required_checks = args.get("required_checks")
        parent_tree = (worker.dispatch_preflight or {}).get("slice_checkout")
        try:
            if not preview and self.worktree_factory:
                routed = route_page_checks(self, worker, project, parent_tree, child_tpl, args)
                if routed is not args:
                    args = routed
                    check_scope = declared_scope = args["check_scope"]
                    required_checks = args.get("required_checks")
            checkout = {} if preview and not explicit_tree else slice_binding(
                self, child_tpl, project, child_scope, args, parent_tree, worker.check_scope, existing_only=preview,
                checkpoint=checkpoint)
        except (ValueError, OSError, RuntimeError, SubprocessError) as exc:
            self.log.append("spawn_rejected", worker_id=worker.id, template=template, reason="slice_checkout", detail=str(exc))
            return f"错误：{exc}", None
        extra_checks = "required_checks" in args
        check_groups = []
        if check_scope:
            scoped_checks = check_scope["checks"]
            if extra_checks:
                scoped_keys = [check_key(item) for item in scoped_checks]
                requested_keys = ([check_key(item) for item in required_checks]
                                  if isinstance(required_checks, list) else None)
                if declared_scope and requested_keys != scoped_keys:
                    problem = "required_checks 与 check_scope.checks 不一致"
                    self.log.append("spawn_rejected", worker_id=worker.id, reason="invalid_check_scope",
                                    template=template, detail=problem)
                    return f"错误：{problem}", None
                if requested_keys is not None and isinstance(required_checks, list):
                    # The scoped request already authorizes these operations with its dependencies.
                    required_checks = [item for item, key in zip(required_checks, requested_keys)
                                       if key not in scoped_keys]
                    extra_checks = bool(required_checks)
            check_groups.append((scoped_checks, check_scope))
            declared_inputs = args.get("required_inputs", [])
            if isinstance(declared_inputs, list):
                args = {**args, "required_inputs": [*declared_inputs, *check_scope.get("baseline_files", [])]}
        if extra_checks:
            check_groups.append((required_checks, None))
        write_tools = tuple(name for name in file_write_operations(
            child_tpl.tools, require_check_receipt=child_tpl.require_check_receipt,
        ) if name in self.external)
        inputs: dict = {}
        outputs: dict = {}
        for field, reason, title, tools in (
            ("required_inputs", "input_unavailable", "必需输入未就绪", None),
            ("required_outputs", "output_not_writable", "必需输出不可写", write_tools),
        ):
            if field not in args:
                continue
            problem = check_declared_paths(project if shared else None, args[field], self.guard,
                                           child_scope, write_tools=tools, parent_scope=worker.scope,
                                           confirmed=inputs if tools is None else outputs,
                                           commands=child_tpl.command_scope or (),
                                           command_available="bash" in self.external)
            if problem:
                path, detail = problem
                if field == "required_outputs" and not write_tools and "write_artifact" in child_tpl.tools:
                    detail += (
                        "。若只需要运行附件，在 task 中要求用 write_artifact 并移除该 required_outputs 路径。"
                        "若没有其他必需输出，也移除 report_required_outputs。"
                        "需要落到项目工作区的文件应由具备相应写权限的模板交付"
                    )
                self.log.append("spawn_rejected", worker_id=worker.id, reason=reason,
                                template=template, path=path, detail=detail)
                return f"错误：{template} 的{title} {path}：{detail}", None

        checked = []
        for checks, binding in check_groups:
            problem = check_declared_checks(project if shared else None, checks, self.guard,
                                            child_scope, "run_checks" in child_tpl.tools and "run_checks" in self.external,
                                            binding)
            if problem:
                path, detail = problem
                self.log.append("spawn_rejected", worker_id=worker.id, reason="check_unavailable",
                                template=template, path=path, detail=detail)
                return f"错误：{template} 的必需检查无法执行 {path}：{detail}", None
            checked.extend(checks)

        if child_tpl.require_candidate_output:
            candidates = {Path(path) for path in (check_scope or {}).get("candidate_files", [])}
            if not any(Path(path) in candidates for path in outputs):
                problem = "实现任务须在 required_outputs 中声明至少一个由本实例交付、列入验收范围的候选文件。纯取证请派给验收者。"
                self.log.append("spawn_rejected", worker_id=worker.id, template=template,
                                reason="missing_candidate_output", detail=problem)
                return f"错误：{problem}", None
        report_outputs = args.get("report_required_outputs", child_tpl.require_candidate_output)
        if type(report_outputs) is not bool or (report_outputs and not outputs) or (child_tpl.require_candidate_output and not report_outputs):
            problem = "report_required_outputs 必须为布尔值，开启时需要通过预检的 required_outputs"
            self.log.append("spawn_rejected", worker_id=worker.id, reason="invalid_report_outputs",
                            template=template, detail=problem)
            return f"错误：{problem}", None
        require_changes = args.get("require_output_changes", False)
        if type(require_changes) is not bool or (require_changes and not report_outputs):
            problem = "require_output_changes 必须为布尔值，开启时需要 report_required_outputs=true"
            self.log.append("spawn_rejected", worker_id=worker.id, reason="invalid_report_outputs",
                            template=template, detail=problem)
            return f"错误：{problem}", None
        reading = {}
        if child_tpl.require_dispatch_reading and not args.get("required_reads"):
            problem = f"{template} 缺少 required_reads，请交付本轮实际使用的实现索引或契约短文。"
            self.log.append("spawn_rejected", worker_id=worker.id, template=template, reason="reading_unavailable", detail=problem)
            return f"错误：{problem}", None
        if "required_reads" in args:
            try:
                if "read" not in tpl.tools or "read" not in child_tpl.tools or "read" not in self.external:
                    raise ValueError("必读材料需要派发者与接手者均有 read 权限")
                reading = dispatch_readings(project if shared else None, args["required_reads"], self.guard,
                                            worker.scope, child_scope)
                for name, doc in reading.items():
                    entry = inputs.setdefault(name, {})
                    if entry.get("sha256_at_dispatch", doc["sha256"]) != doc["sha256"]:
                        raise ValueError(f"必读文件已改变：{name}")
                    entry["sha256_at_dispatch"] = doc["sha256"]
            except (OSError, RuntimeError, ValueError) as exc:
                self.log.append("spawn_rejected", worker_id=worker.id, template=template, reason="reading_unavailable",
                                detail=str(exc))
                return f"错误：required_reads：{exc}", None
        try:
            plan = {**seat, **checkout} if seat else prepare_dispatch_cases(self, worker, tpl, child_tpl, template, args, check_scope,
                                          project if shared else None, child_scope, checkout, preview=preview)
            if work_id:
                plan["work_id"] = work_id
                if (parent_plan or {}).get("verify_existing"):
                    plan["verify_existing"] = True
                    if parent_plan.get("preparation_only"):
                        parent_plan = dict(parent_plan)
                        plan["preparation_only"] = parent_plan.pop("preparation_only")
                if recheck:
                    plan["recheck_of"] = recheck
            if work_id or seat:
                # An intermediate commit carries the same local agreement
                # that its producer got, including higher-level agreements.
                source = self.workers[checkpoint["owner"]] if checkpoint else worker
                inherited = source.dispatch_preflight or {}
                contracts = list(inherited.get("ancestor_contracts", []))
                if contract := inherited.get("shared_contract"):
                    contracts.append(contract)
                if contracts:
                    plan["ancestor_contracts"] = list(dict.fromkeys(contracts))
                if brief:
                    plan["shared_contract"] = brief["key"]
            if "model" in args:
                plan["model_choice"] = args["model"]
            plan.update(browser_dispatch)
            if self.additional_dispatch_check and (problem := self.additional_dispatch_check(template)):
                raise ValueError(problem)
            if preview:
                return "预检通过", "preview"
            if not checkout and shared and not child_tpl.implementation_worktree:
                source_dir = parent_tree or (worker.dispatch_preflight or {}).get("tool_directory")
                if source_dir:
                    plan["tool_directory"] = source_dir
            if retained:
                plan["retained_checkouts"] = retained
                self.log.append("slice_checkout_retained", worker_id=worker.id, template=template,
                                retained=retained, checkout=checkout.get("slice_checkout"))
        except (ValueError, OSError, RuntimeError) as exc:
            self.log.append("spawn_rejected", worker_id=worker.id, template=template, reason="acceptance_plan", detail=str(exc))
            return f"错误：{template} 验收派单未就绪：{exc}", None
        preflight = None
        if inputs or outputs or checked or handoff or plan:
            preflight = {"workspace": str(project), "inputs": inputs, "outputs": list(outputs),
                         "checks": checked, **plan}
            if reading:
                preflight["reading_packet"] = reading
            if handoff:
                preflight["check_receipt"] = handoff
            if handoff_state:
                preflight["check_receipt_state"] = handoff_state
            if report_outputs:
                preflight["report_required_outputs"] = True
            if require_changes:
                preflight["require_output_changes"] = True
        if previous is not None:
            child_id = previous[0]
            self.log.append("spawn_deduplicated", worker_id=worker.id, existing=child_id, key=dedupe_key,
                            recovered=True)
            result = f"已沿用中断前派发的子 worker {child_id}"
            if wait:
                result += "\n" + self._tool_wait_workers(worker, tpl, {"worker_ids": [child_id]})
            return result, child_id
        worktree_ref = ""
        revision = getattr(self.worktree_factory, "revision", None)
        if fork_context and revision is not None and not self.shared_workspace:
            try:
                worktree_ref = revision(project)
            except Exception as exc:  # The revision resolver is supplied by the host.
                detail = redact_secrets(str(exc))[:400]
                self.log.append("spawn_rejected", worker_id=worker.id, template=template,
                                reason="fork_revision_unavailable", detail=detail)
                return f"错误：无法锁定父工作区的提交：{detail}", None
        with self._lock:
            existing_id = self._spawn_keys.get(dedupe_key)
            if checkout and any(w.id != existing_id and (w.dispatch_preflight or {}).get("slice_checkout")
                                == checkout["slice_checkout"] for w in self.workers.values()):
                return "错误：该切片工作树已分配，返修请联系原实例；独立切片请使用自己的工作树。", None
            existing = self.workers.get(existing_id) if existing_id else None
            if existing is not None and dedupe_key.startswith("owner:") and existing.status in ("done", "failed"):
                self.log.append("spawn_deduplicated", worker_id=worker.id, existing=existing.id, key=dedupe_key)
                return (f"职责 {dedupe_key} 已由 {existing.id} 负责。先读第 {existing.delivery} 轮报告；有新差分时"
                        f"用 send_worker 指定 after_delivery={existing.delivery} 续派。此请求未创建新实例。"), None
            if existing is not None and (existing.status in ("pending", "queued", "running")
                                         or existing.id in self._followups or existing.id in self._executions):
                self.log.append("spawn_deduplicated", worker_id=worker.id,
                                existing=existing.id, key=dedupe_key)
                return (f"错误：重复派发 {template}；已有活跃 worker {existing.id} "
                        f"在做同一个 dedupe_key。用 wait_workers 接收结果；有新信息时向原负责人 send_worker。"), None
            history = copy.deepcopy(self._live_messages.get(worker.id, [])) if fork_context else None
            if parent_plan and (work_id or seat) and (tpl.coordination_only or not file_write_operations(
                    tpl.tools, require_check_receipt=tpl.require_check_receipt)):
                parent_plan = {**parent_plan, "integration_base": checkout["slice_base"]}
            if (work_id or seat) and brief:
                if problem := publish_shared(self, worker, brief):
                    return problem, None
            child = self._create_worker(template, task, parent=worker, depth=worker.depth + 1,
                                        scope=granted, dedupe_key=dedupe_key, check_scope=declared_scope,
                                        dispatch_preflight=preflight, inherited_messages=history,
                                        dispatch_sha256=signature, worktree_ref=worktree_ref,
                                        parent_plan=parent_plan if (work_id or seat) else None)
            if child is not None:
                self._spawn_keys[dedupe_key] = child.id
        if child is None:
            return f"错误：子 worker 被资源或深度限制拒绝{self._resource_line()}", None
        if self.refresh_check_scope:
            try:
                self.refresh_check_scope(self, child)
            except (ValueError, RuntimeError, OSError) as exc:
                self._finish(child, "invalid_check_scope", reported=False, last_text=str(exc))
                return f"错误：{child.id} 派工验收范围无效：{exc}", None
        if fork_context:
            self.log.append("worker_forked", worker_id=child.id, parent=worker.id,
                            messages=len(child.inherited_messages))

        branch_notice = (f"；来源 {checkout['origin_checkout']} ({checkout['origin_branch']}) @ {checkout['slice_base']}，"
                         f"切片 {checkout['slice_checkout']} ({checkout['slice_branch']})" if checkout else "")
        if retained:
            branch_notice += "；旧树或分支已完整保留，整合前核对其中差异：" + json.dumps(retained, ensure_ascii=False)
        if wait:
            self._run_child_worker(child)    # 进程模式走子进程，否则内联执行
            summary = clip_text(child.report.summary if child.report else "", 2000, "子报告")
            # 子 worker 的 hook 可能又派了 worker（如 review），它们的成败父 worker 必须看得见。
            with self._lock:
                grandchildren = [w for w in self.workers.values() if w.parent_id == child.id]
            extra = ""
            if grandchildren:
                extra = "\n子 worker 的派生：" + "; ".join(
                    f"{w.id}({w.template}) {w.status}" for w in grandchildren
                )
            return (f"子 worker {child.id} 已完成，status={child.status}；report: {summary}"
                    f"{extra}{branch_notice}{self._resource_line()}"), child.id
        try:
            self._submit(child)
        except (OSError, RuntimeError) as exc:
            detail = redact_secrets(f"{type(exc).__name__}: {exc}")
            self.log.append("worker_error", worker_id=child.id, delivery=child.delivery, error=detail)
            reason = self._worker_interrupt_reason(child) or "submission_failed"
            self._finish(child, reason, reported=False, last_text=f"派发失败：{detail}")
            return f"错误：子 worker {child.id} 派发失败：{detail}", None
        return f"子 worker {child.id} 已在后台启动{branch_notice}；用 wait 汇合{self._resource_line()}", child.id
