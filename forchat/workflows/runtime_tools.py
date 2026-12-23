"""ToolsMixin：工具分发与运行时工具实现（spawn/report/wait/stop/state/artifact）。"""
from __future__ import annotations

import contextlib
import json
from collections.abc import Callable
from functools import partial
from subprocess import SubprocessError

from ..check_evidence import read_check_evidence, unique_keys
from ..primitives.check_receipt import handoff_receipt_current
from ..primitives.file_versions import guard_known_version
from ..primitives.report_read import read_report, resolve_report_target
from ..primitives.runtime_artifacts import write_worker_artifact
from ..primitives.runtime_images import normalize_image_result
from ..primitives.runtime_tool_pipeline import (
    background_options,
    nested_fields,
    record_rejection,
    run_operation,
    run_program,
)
from ..primitives.tool_receipt import record_tool_result
from ..primitives.types import WorkerInstance
from ..primitives.workspace import command_output_problem, worker_root
from ..secrets_runtime import redact_secrets
from ..tool_aliases import concrete_tool_name
from .candidate_verification import review_after_verification
from .check_binding import refresh_scope_problem
from .claiming import board_action, needs_claim
from .command_scope import match_scoped_command
from .definition import WorkerTemplate
from .delivery.delivery_commands import before_delivery, delivery_plan
from .delivery.delivery_records import strict_commit
from .delivery.project_delivery import seed_context
from .delivery.runtime_project_commands import (
    command_expectation,
    local_shell,
    prepare_command_case,
    prepare_shell,
    production_command_problem,
    record_command_outcome,
    recover_inspection,
)
from .delivery.workbench_evidence import accepted_package_command
from .dispatch_acceptance import finish_command
from .dispatch_paths import empty_dispatch_search, path_refusal_hint, worker_tool_paths
from .integration_precheck import prepare_partial_check, settle_project_step
from .model_tools import invoke_operation, model_call
from .report_input import normalize_report, recover_report_draft
from .runtime_memory_tools import MemoryToolsMixin
from .runtime_specs import effective_tool_names
from .runtime_tool_effects import (
    observe_tool_execution,
    record_observed_tool_effects,
    update_worker_display,
)
from .runtime_wait import WaitMixin
from .slice_check_scope import (
    CheckRequestError,
    partial_check_result,
    partial_development_checks,
    prepare_bound_check,
)
from .workflow_gates import deferred_acceptance


class ToolsMixin(MemoryToolsMixin, WaitMixin):
    def _execute_tool(
        self, worker: WorkerInstance, tpl: WorkerTemplate, call: dict, messages: list[dict]
    ) -> str:
        from ..isolation import LocalDevelopment, command_scope, visual_worktree_scope
        from ..powershell_session import worker_shell

        public = name = call["name"]
        direct_command_scope = tpl.command_scope if tpl.dispatch_acceptance != "commands" else None
        record_result = partial(record_tool_result, self, worker, call_id=call.get("id"), public=public)
        log_call = partial(self.log.append, "tool_call", worker_id=worker.id, delivery=worker.delivery,
                           tool=public, tool_call_id=call.get("id"), **nested_fields(worker))
        recovered = False
        try:
            args = json.loads(call["arguments"] or "{}", object_pairs_hook=unique_keys if name == "report" else None)
        except (ValueError, RecursionError) as exc:
            args = (recover_inspection(call["arguments"]) if name == "bash"
                    and isinstance(self.isolation, LocalDevelopment) else None)
            if name == "report" and deferred_acceptance(self.wf):
                args = recover_report_draft(worker, call["arguments"], exc)
            if args is None:
                log_call(arguments={}, invalid_arguments=True)
                self.log.append("tool_error", worker_id=worker.id, delivery=worker.delivery,
                                tool=name, tool_call_id=call.get("id"), error=str(exc), paired=True)
                hint = {"dispatch":"该批次没有派出。只重发简短任务和验收目标，共用内容集中在 shared。",
                        "report":"本次未提交。每个目标只写一句观察，长记录引用文件，路径用正斜杠。"}.get(public, "")
                return record_result(name, f"错误：参数不是合法 JSON（{exc}）" + hint, refusal="invalid")
            recovered = True

        if needs_claim(worker) and name not in ("board","rename","update_worker_status","compress"):
            log_call(arguments=args)
            return record_result(name,"错误：请先在共享任务板用 board(action=\"claim\", choices=[...]) 认领一项，再开始工作。",rejection="claim_required")
        submitted = args
        try:
            name, args = model_call(self, worker, tpl, name, args)
        except ValueError as exc:
            log_call(arguments=submitted)
            return record_result(public, f"错误：{exc}", rejection="invalid_operation")
        if recovered or name != public or args is not submitted:
            call = {**call, "name": name, "arguments": json.dumps(args, ensure_ascii=False)}
        if issue := production_command_problem(self, worker, name, args):
            log_call(arguments=submitted)
            return record_result(name, "错误：" + issue, rejection="release_owned_by_entry")
        early = name=="run_checks" and nested_fields(worker).get("trigger")=="merge"
        plan = (delivery_plan(self, worker) if not early and tpl.coordination_only and name in ("bash", "run_checks")
                and worker.report is None else None)
        precheck = None
        if plan and name == "run_checks" and name in tpl.tools:
            try:
                args, precheck = prepare_partial_check(self, worker, tpl, args, plan)
            except (OSError, RuntimeError, ValueError, SubprocessError) as exc:
                log_call(arguments=submitted)
                return record_result(name, f"错误：整合预检未执行，{exc}")
            if precheck:
                early = True
                log_call = partial(log_call, trigger="preflight")
                call = {**call, "arguments": json.dumps(args, ensure_ascii=False)}
        if plan and name == "run_checks" and not early:
            if plan.pending and not plan.covered_by(worker, args, self.workspace.root):
                log_call(arguments=submitted)
                return record_result(name, "错误：" + plan.pending, rejection="pending_delivery_commands")
            if plan.commands:
                if issue := plan.candidate_problem(self.workspace.root):
                    log_call(arguments=submitted)
                    return record_result(name, "错误：" + issue)
                args = plan.with_output_candidates(args)
        had_scope = bool(worker.check_scope)
        unavailable = {}
        if not early and (problem := refresh_scope_problem(self, worker, tpl, name, args)):
            partial_batch = partial_development_checks(self, worker, tpl, args) if name == "run_checks" else None
            if not partial_batch:
                log_call(arguments=submitted)
                return record_result(name, problem)
            args, unavailable = partial_batch
            call = {**call, "arguments": json.dumps(args, ensure_ascii=False)}
        delivery_closed = worker.report is not None
        pinned_baseline = None
        if not early and not unavailable and not delivery_closed and name == "run_checks" and name in tpl.tools and isinstance(args, dict):
            try:
                args, pinned_baseline = prepare_bound_check(self, worker, tpl, args, plan)
            except CheckRequestError as exc:
                # An inadmissible scope was never passed to the verifier. Keep
                # the refusal traceable without fabricating a verifier call.
                return record_rejection(self, worker, name, call.get("id"), exc.reason, str(exc), before_call=True)
            # A strict check may have just been bound for the first time, after
            # the build was carried. Do not run that check against stale records.
            if plan and not had_scope and plan.origins and strict_commit(worker.check_scope):
                plan = delivery_plan(self, worker)
                if plan.records_pending:
                    log_call(arguments=submitted)
                    return record_result(name, "错误：" + plan.pending, rejection="pending_delivery_commands")
            call = {**call, "arguments": json.dumps(args, ensure_ascii=False)}

        binding = worker.dispatch_preflight or {}
        shell_dir = None
        if (name == "bash" and isinstance(self.isolation, LocalDevelopment)
                and isinstance(args, dict) and not args.get("show_window")):
            session = worker_shell()
            tree = binding.get("slice_checkout") or binding.get("tool_directory")
            if (tree and session and session.cwd and self.workspace
                    and session.cwd.is_relative_to(self.workspace.root / tree)):
                shell_dir = str(session.cwd)
        bind_paths = partial(worker_tool_paths, binding, shell_dir=shell_dir, factory=self.worktree_factory,
                             project=self.workspace.root if self.workspace else None)
        try:
            bound_args = bind_paths(concrete_tool_name(name), args)
        except ValueError as exc:
            log_call(arguments=submitted)
            return record_result(name, f"错误：{exc}", rejection="invalid_output")
        location = ({f"effective_{key}": bound_args[key] for key in ("cwd", "path", "output") if key in bound_args}
                    if bound_args is not args else {})
        if name == "bash" and direct_command_scope and isinstance(args, dict):
            scoped = match_scoped_command(direct_command_scope, args)
            if scoped is None or scoped.outputs:
                location = {}
        if recovered:
            location["recovered_arguments"] = True
        if public != name:
            location["operation"] = name
        call_event = log_call(arguments=submitted if name != public else args, **location)
        if delivery_closed:
            return record_result(name, "本轮已提交报告，后续操作需要新一轮交付。")
        if not isinstance(args, dict):
            kind = "report_rejected" if name == "report" else "tool_error"
            self.log.append(kind, worker_id=worker.id, tool=name, reason="invalid_arguments")
            return record_result(name, f"错误：{name} 参数必须是 JSON 对象", refusal="invalid")
        requested = args
        try:
            args, background = background_options(worker, name, args)
        except ValueError as exc:
            return record_result(name, f"错误：{exc}", refusal="invalid")
        if name == "report":
            args = normalize_report(worker, args, deferred=deferred_acceptance(self.wf))
        if name not in effective_tool_names(tpl.tools, explicit_tools=tpl.explicit_tools, external=self.external):
            return record_rejection(self, worker, name, call.get("id"), "not_in_whitelist",
                                    f"错误：模板 {tpl.name} 没有授权使用工具 {name}。请改用已提供的工具，或向派发者说明缺少的能力和待完成项。")
        operation = concrete_tool_name(name)
        expectation = {}
        ordinary = diagnostic = False
        refresh = None
        evidence_note = ""
        if name == "bash":
            args, plan, ordinary, diagnostic, refusal, evidence_note = prepare_shell(
                self, tpl, worker, args, plan, background)
            if refusal:
                return record_result(name, refusal, rejection="delivery_command" if tpl.coordination_only else None)
            if plan and plan.records_pending and (refresh := plan.record_step(self, worker, args["command"])):
                args = {**args, "command": list(refresh.command)}
            call = {**call, "arguments": json.dumps(args, ensure_ascii=False)}
        if name == "write_delivery_manifest":
            try:
                args = self._delivery_manifest_write(worker, tpl, args)
            except (OSError, RuntimeError, ValueError) as exc:
                self.log.append("tool_rejected", worker_id=worker.id, tool=name, reason="invalid_delivery_manifest")
                return record_result(name, f"错误：{exc}")
            operation = "write_file"
            call = {**call, "arguments": json.dumps(args, ensure_ascii=False)}
        pending_case = None
        if name == "bash":
            pending_case, note = prepare_command_case(self, worker, tpl, args, call_event,
                                                      ordinary=ordinary, diagnostic=diagnostic)
            if note:
                return record_result(name, note)
            try:
                expectation = command_expectation(args, pending_case, tpl, ordinary)
            except ValueError as exc:
                return record_result(name, f"错误：{exc}", rejection="invalid_expectation")
            if expectation and not pending_case:
                args = {k: v for k, v in args.items() if k not in expectation}
            call = {**call, "arguments": json.dumps(args, ensure_ascii=False)}
        tree = binding.get("slice_checkout") or binding.get("tool_directory")
        command = match_scoped_command(direct_command_scope, args) if (
            name == "bash" and direct_command_scope and not diagnostic) else None
        if name == "bash" or requested is not args:
            bound_args = args if command else bind_paths(operation, args)
        bound_args = guard_known_version(self, worker, operation, bound_args)
        if bound_args is not args:
            args = bound_args
            call = {**call, "arguments": json.dumps(args, ensure_ascii=False)}
        command_root = None
        if name == "bash" and direct_command_scope and command is None and not ordinary and not local_shell(self):
            return record_result(name, "错误：命令超出模板授权。请选择 command_scope 中的命令，原样提交参数数组。",
                                 rejection="command_scope")
        if command:
            command_root = worker_root(worker, self.workspace)
            if blocked := command_output_problem(command_root, command, self.guard, worker.scope):
                path, refusal_reason = blocked
                self.log.append("tool_denied", worker_id=worker.id, delivery=worker.delivery, tool=name, tool_call_id=call.get("id"), path=path, reason=refusal_reason)
                return record_result(name, f"错误：输出不可写 {path}：{refusal_reason}")
            if tree and not command.outputs:
                args = {**args, "cwd": tree}
                call = {**call, "arguments": json.dumps(args, ensure_ascii=False)}

        if self.guard is not None and not (command and command.outputs):
            reason = self.guard(operation, call["arguments"] or "{}", worker.scope)
            if reason:
                self.log.append("tool_denied", worker_id=worker.id, delivery=worker.delivery, tool=name, tool_call_id=call.get("id"), reason=reason)
                hint = path_refusal_hint(args, worker_root(worker, self.workspace), tree)
                return record_result(name, f"错误：策略拒绝执行 {name}：{reason}{hint}", refusal="denied")

        reuse = command if command and command.reuse_outputs else None
        if plan and name == "bash" and args.get("observe_outputs"):
            reuse = plan.reusable_command(self.workspace.root, args["command"])
        if reuse and not refresh and name in self.external:
            if current := reuse.current_outputs(command_root or self.workspace.root):
                receipt = {"reused": True, "candidate_files": current}
                if plan and (built := plan.origins.get(tuple(args["command"]))):
                    receipt.update(built_at=built, verified_at=plan.commit)
                    if built != plan.commit:
                        receipt["note"] = ("已核对构建输入和每个输出摘要，沿用原始构建产物。"
                                           "仍须在当前候选上按原参数核对发布记录、验包和独验。")
                if len(current) == 1:
                    (path, digest), = current.items()
                    receipt.update(path=path, sha256=digest)
                result = redact_secrets(json.dumps(receipt, ensure_ascii=False))
                self.log.append("command_outputs_reused", worker_id=worker.id, tool=name,
                                delivery=worker.delivery, tool_call_id=call["id"], candidate_files=current)
                return record_result(name, result, command_status={"passed":True, "reused":True})

        if name == "glob" and name in self.external and empty_dispatch_search(self.worktree_factory, args):
            return record_result(name, "（命中 0 个文件，本轮尚未创建工作树）", value={"paths": [], "truncated": False})

        handlers: dict[str, Callable] = {
            "compress": partial(self._tool_compress, messages=messages),
            "board":partial(board_action,self),
            "run_code":run_program,
            "update_worker_status": partial(update_worker_display, self.log, rename_only=public == "rename"),
            "rename": partial(update_worker_display, self.log, rename_only=True),
            "spawn": partial(self._tool_spawn_batch, collect=True) if public == "dispatch" else self._tool_spawn,
            "spawn_batch": partial(self._tool_spawn_batch, collect=public == "dispatch"),
            "report": self._tool_report,
            "read_state": self._tool_read_state,
            "write_note": self._tool_write_note,
            "write_plan": self._tool_write_plan,
            "read_plan": self._tool_read_plan,
            "read_worker_plan": self._tool_read_worker_plan,
            "read_plan_history": self._tool_read_plan_history,
            "write_artifact": self._tool_write_artifact,
            "read_worker_report": self._tool_read_worker_report,
            "inspect_worker": self._tool_inspect_worker,
            "wait_workers": self._tool_wait_workers,
            "stop_worker": self._tool_stop_worker,
            "restart": self._tool_restart,
            "write_fact": self._tool_write_fact,
            "read_facts": self._tool_read_facts,
            "write_contract": self._tool_write_contract,
            "read_contracts": self._tool_read_contracts,
            "verify_contract": self._tool_verify_contract,
            "propose_contract_change": self._tool_propose_contract_change,
            "decide_contract_change": self._tool_decide_contract_change,
            "check_contract_coverage": self._tool_check_contract_coverage,
            "send_worker": self._tool_send_worker,
        }
        handler = handlers.get(name)
        context = (
            self.worker_context(worker.id)
            if self.worker_context is not None
            else contextlib.nullcontext()
        )
        accepted = accepted_package_command(self, worker, args, pending_case)
        if accepted:
            args = {**args, "observe_outputs": list(accepted.outputs)}
            call = {**call, "arguments": json.dumps(args, ensure_ascii=False)}
        expected_negative = name == "bash" and bool(expectation.get("expected_exit"))
        scope = observe_tool_execution(self, worker, operation, call_event, args, accepted, expected_negative,
                                       formal=plan is not None)
        originals = before_delivery(self, worker, args) if plan and name == "bash" else {}
        implementation = self.external.get(operation) if handler is None else None
        if handler is not None:
            invoke = partial(handler, worker, tpl, args)
        elif implementation:
            invoke = partial(invoke_operation, implementation[1], public, operation, call["arguments"] or "{}", tpl)
        else:
            return f"错误：工具 {operation} 没有实现"

        def perform():
            stage = refresh.stage(self.workspace.root) if refresh else contextlib.nullcontext()
            if plan and plan.seed:
                stage = seed_context(self.workspace.root, args["command"])
            with context, visual_worktree_scope(tree), stage, scope as execution, command_scope(operation):
                value = invoke()
            return value, execution

        def settle(pair, record_result=record_result):
            result, execution = pair
            if handler is None:
                record_result = partial(record_result, returned=True)
            payload = getattr(result, "value", None)
            record_result = partial(record_result, value=payload)
            result = normalize_image_result(result)
            if name == "bash" and args.get("preview") is not None:
                return record_result(name, redact_secrets(str(result)),
                                     command_status={"passed": not str(result).startswith("错误"), "preview": True})
            if unavailable:
                result = partial_check_result(result, execution, unavailable)
            result = redact_secrets(str(result))
            if evidence_note:
                result += redact_secrets(evidence_note)
            if pinned_baseline and (evidence := read_check_evidence(result)) and evidence["baseline"] != pinned_baseline:
                result = "错误：检查回执的基准与工作流验收声明不匹配。"
            if plan and name == "run_checks" and plan.output_proofs:
                if issue := plan.candidate_problem(self.workspace.root, result=result, scope=args):
                    result = "验收总结果：FAIL\n" + issue
            if pending_case:
                result = finish_command(self, worker, pending_case, result, call_event, execution)
            if operation == "bash":
                result = record_command_outcome(worker, args.get("command"), result, expectation, pending_case, execution)
                record_result = partial(record_result, command_status=execution["outcome"])
            result = record_observed_tool_effects(self, worker, operation, result, args, call_event, execution)
            if precheck:
                result = precheck.finish(self, worker, args, result, (execution or {}).get("check_items"))
            if not early and name in ("run_checks", "wait_workers") and not result.startswith("错误"):
                result += review_after_verification(self, worker, tpl)
            if command and command.reuse_outputs and (command_root is None or command.current_outputs(command_root) is None):
                execution["outcome"]["passed"] = False
                self.log.append("command_outputs_mismatch", worker_id=worker.id, tool=name, paths=list(command.outputs))
                result = "错误：命令没有生成与声明 SHA-256 一致的完整文件。\n" + result
            if plan and name == "bash":
                return settle_project_step(self, worker, plan, args, result, execution, originals, refresh,
                                           payload, record_result, call["id"])
            return record_result(name, result, check_items=(execution or {}).get("check_items") if name == "run_checks" else None)

        return run_operation(worker, implementation, perform, settle, background=background)

    def _delivery_manifest_write(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> dict:
        if not tpl.require_check_receipt:
            raise ValueError("只有 require_check_receipt 模板可以写入验收交付清单")
        preflight = worker.dispatch_preflight or {}
        path = args.get("path")
        if set(args) != {"path"} or not isinstance(path, str) or path not in preflight.get("outputs", []):
            raise ValueError("path 必须是派发时声明的必需输出之一")
        handoff = preflight.get("check_receipt", {})
        state = preflight.get("check_receipt_state")
        workspace = worker_root(worker, self.workspace)
        expected = preflight.get("check_scope_baseline") or handoff.get("baseline")
        if (not expected or not isinstance(state, dict) or not handoff_receipt_current(workspace, state, expected_baseline=expected)
                or any(handoff.get(key) != state[key] for key in ("baseline", "candidate_files"))):
            raise ValueError("交付清单的验收回执已失效或与工作流声明不一致")
        paths = [*state["candidate_files"], *state["baseline_files"], *(item["script"] for item in state["checks"])]
        if (workspace / path).resolve() in {(workspace / item).resolve() for item in paths}:
            raise ValueError("交付清单不能覆盖已核验的文件")
        payload = {"baseline": state["baseline"], "files": state["candidate_files"]}
        return {"path": path, "content": json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"}

    def _tool_restart(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        """自己重启自己：同一个 worker 实例，清空对话，事实保留。"""
        new_task = str(args.get("task") or "").strip()
        if new_task:
            worker.task = new_task
            worker.last_instruction = ""
        worker.restart_requested = True
        self.log.append("worker_restart_requested", worker_id=worker.id,
                        task=worker.task)
        return "已请求重启本 worker：本轮结束后清空对话重新开始（事实保留）"

    def _tool_write_fact(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        name = str(args.get("name") or "").strip()
        content = str(args.get("content") or "").strip()
        if not name or not content:
            return "错误：write_fact 需要 name 与 content"
        owner = self.facts_owner(worker)
        try:
            self.save_fact(owner, name, content)
        except ValueError as exc:
            return f"错误：{exc}"
        self.log.append("fact_written", worker_id=worker.id, owner=owner,
                        name=name, chars=len(content))
        return f"已为 {owner} 记录事实 {name}（{len(content)} 字符，落盘长期保存）"

    def _tool_read_facts(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        target = str(args.get("worker_id") or "").strip()
        owner = target or self.facts_owner(worker)
        facts = self.load_facts(owner)
        if not facts:
            return f"（{owner} 还没有事实）"
        return "\n".join(f"- {name}: {content}" for name, content in facts.items())

    def _tool_stop_worker(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        target_id = str(args.get("worker_id") or "")
        target = self.workers.get(target_id)
        if target is None:
            return f"错误：没有 worker {target_id}"
        if target.status in ("done", "failed", "killed"):
            return f"worker {target_id} 已结束（{target.status}）"

        self._request_stop(target_id)
        self.log.append("worker_stop_requested", worker_id=target_id, by=worker.id)
        return f"已请求停止 {target_id}（协作式：下一分片/下一轮退出，不会立刻杀掉）"

    def _request_active_stops(self) -> int:
        count = 0
        with self._lock:
            for wid, item in self.workers.items():
                if item.status in ("pending", "queued", "running") or wid in self._followups:
                    self._request_stop(wid)
                    count += 1
        self._cancel_queued_workers()
        if count:
            self._pause_event.set()
        return count

    def stop_all(self) -> int:
        """Request cooperative stop for active and queued work in this run."""
        self._continuation_cancelled.set()
        count = self._request_active_stops()
        if previews := getattr(self, "previews", None):
            previews.close()
        if count:
            self.log.append("stop_all_requested", workers=count)
        return count

    def _resource_line(self) -> str:
        info = self.resources()
        tokens = info["tokens"]
        token_summary = (f"剩余总预算 {tokens['remaining']} tokens / 共 {tokens['limit']}"
                         if tokens["limit"] else f"已用 {tokens['used']} tokens")
        return (
            f"（{token_summary}；"
            f"活跃 worker {info['workers']['active']} / {self.wf.limits.get('max_workers', 16) or '不限'}；"
            f"累计创建 {info['workers']['created']}"
            f" / {self.wf.limits.get('max_total_workers') or '不限'}）"
        )

    def _tool_write_artifact(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        return write_worker_artifact(self, worker, args)

    def _tool_read_worker_report(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        with self._lock:
            target, error = resolve_report_target(self.workers, str(args.get("worker_id") or ""))
            if target is None:
                return error
            return read_report(target, args, followup_pending=target.id in self._followups)
