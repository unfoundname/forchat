"""Bind delivery receipts to the integrated project and its declared entry points."""
import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from subprocess import SubprocessError

from ...atomic_file import ordinary_project_file
from ...check_evidence import file_fingerprints
from ...check_specs import DEFAULT_CHECK_TIMEOUT
from ...command_result import delivery_succeeded
from ...node_check_entries import NPM_INSTALL, locked_install
from ...preview_spec import PREVIEW_SCHEMA
from ...primitives.workspace import command_output_problem, worker_root
from ..command_scope import (
    ScopedCommand,
    match_scoped_command,
    parse_command_scope,
    scoped_command_spec,
)
from ..dispatch_paths import registered_slice
from ..requirement_recheck import rechecked_work
from ..slice_reconciliation import before_integration, replaced_work
from .delivery_evidence import DeliveryEvidence
from .delivery_inputs import build_signature, carry_builds, same_declaration
from .delivery_offers import (
    _argv,
    _checkable,
    _history,
    _update_offers,
    merged_commands,
)
from .delivery_records import INTEGRATION_GAP, RecordRefresh, stale_record, strict_commit
from .entry_command_plan import (
    check_output_paths,
    existing_project_command,
    project_install,
    proposed_project_command,
)
from .node_build_inputs import record_stage
from .package_commands import package_invocation
from .project_delivery import finish_seed, validate_outputs
from .rebuilt_archives import keep_signed_archives, signed_archives


def can_offer_commands(runtime, worker):
    parent = runtime.workers.get(worker.parent_id) if worker and worker.parent_id else None
    return bool(parent and runtime.wf.workers[parent.template].coordination_only
                and runtime.wf.workers[worker.template].implementation_worktree
                and (worker.dispatch_preflight or {}).get("slice_checkout"))


_ARGV = {"type": "array", "items": {"type": "string"}, "minItems": 2}
OFFER_SCHEMA = {
    "type": "array", "items": {"oneOf": [
        {"type": "object", "additionalProperties": False, "required": ["command", "preview"],
         "properties": {"command": _ARGV, "preview": PREVIEW_SCHEMA}},
        _ARGV, {"type": "object", "additionalProperties": False, "required": ["command"],
                "properties": {"command": _ARGV,
                    "inputs":{"type":"array","minItems":1,"maxItems":128,"items":{"type":"string"},
                              "description":"补充构建实际使用的文档等 Git 文件或目录。不能排除其他源码、配置和资源。"},
                    "outputs": {"type": "array", "minItems": 1,
                                                             "items": {"type": "string"}}}},
    ]},
    "description": "仅交付入口负责人在 PASS 回执填写。主控会执行每一项。只提交脚本，产物不进 Git。生成文件时声明输出路径，例如"
                   '[{"command":["python","build.py"],"outputs":["dist/app.zip"]},["node","verify.mjs"]]。'
                   "支持已提交的项目脚本、node --test 指定测试文件、python -m 项目模块和有锁文件的 npm ci 或 pnpm install --frozen-lockfile。"
                   '提供浏览器预览时交回 {"command":["node","scripts/preview.mjs","--port","{port}"],'
                   '"preview":{"name":"app","health":"/"}}。由主控在整合根按需启动。不要重复登记 run_checks 的检查。',
}


def normalize_delivery_commands(args):
    commands = args.get("delivery_commands")
    if isinstance(commands, list):
        args["delivery_commands"] = [
            item["command"] if isinstance(item, dict) and set(item) == {"command"} else item
            for item in commands]


def handoff_problem(runtime, worker, args):
    if "delivery_commands" not in args:
        return ""
    if not can_offer_commands(runtime, worker):
        return "错误：只有直属实现负责人可交付 delivery_commands。"
    if args["verdict"] != "PASS":
        # A blocked owner must still be able to report. Never authorize an unfinished entry.
        args.pop("delivery_commands")
        return ""
    try:
        tree = registered_slice(runtime.worktree_factory, runtime.workspace.root,
                                worker.dispatch_preflight["slice_checkout"])
        commands = args["delivery_commands"]
        issues = []
        for index, entry in enumerate(parse_command_scope(commands, delivery=True), 1):
            validate_outputs(entry)
            try:
                check_output_paths(tree, entry.outputs)
                if not proposed_project_command(tree, runtime.workspace.root, entry.argv):
                    raise ValueError("请用已提交的项目脚本、模块或锁定依赖的安装入口。"
                                     "若包脚本尚未合入，可直接登记本树已提交的脚本及其输出。")
            except ValueError as exc:
                issues.append(f"第 {index} 项 {list(entry.argv)[:3]}，{exc}")
        if issues:
            raise ValueError("\n".join(issues) + "\n请修正上述条目，保留其他有效命令后一起补交 delivery_commands。")
    except (OSError, RuntimeError, ValueError, SubprocessError) as exc:
        return f"错误：delivery_commands 无效，{exc}"
    return ""


@dataclass(frozen=True)
class DeliveryPlan(DeliveryEvidence):
    commit: str = ""
    commands: tuple[ScopedCommand, ...] = ()
    pending: str = ""
    work_pending: bool = False
    checkable: tuple[tuple[str, ...], ...] = ()
    output_proofs: dict[str, str] = field(default_factory=dict)
    reusable: dict[tuple[str,...], ScopedCommand] = field(default_factory=dict)

    outstanding: tuple[str, ...] = ()
    origins: dict[tuple[str, ...], str] = field(default_factory=dict)
    producers_pending: tuple[ScopedCommand, ...] = ()
    records_pending: dict[tuple[str, ...], dict] = field(default_factory=dict)
    seed: bool = False
    project_entry: bool = False
    directories: dict[str, list[str]] = field(default_factory=dict)

    def record_step(self, runtime, worker, argv):
        if not self.records_pending:
            return None
        receipt = self.records_pending.get(tuple(argv))
        if not receipt:
            return None
        root = runtime.workspace.root
        try:
            checks = {c["script"] for c in (worker.check_scope or {}).get("checks", [])}
            if receipt.get("verify_payload"):
                verifier = ("npm", "run", "verify:release")
                build = ("npm", "run", "build")
                if (self.origins.get(build) != self.commit
                        or not any(c.argv == verifier and not c.outputs and not c.preview for c in self.commands)
                        or not existing_project_command(root, verifier)):
                    return None
                outputs = {k:v for k,v in self.output_proofs.items() if k.startswith("dist/")}
                return RecordRefresh.for_payload(root, verifier, receipt, self.commit, outputs, checks)
            step = record_stage(root, self.commit, argv)
            if not step or not existing_project_command(root, step):
                return None
            valid = carry_builds(root, self.commit, (), [receipt], self.commit, verified_checks=checks)
            if valid:
                return RecordRefresh.bind(root, step, valid[0])
        except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError, RecursionError, SubprocessError):
            pass
        # With no trustworthy boundary execute the original, already approved command.
        return None


def preserved_outputs(runtime, worker):
    """Only host-observed bytes can be left in place across a repair merge."""
    if not runtime.wf.workers[worker.template].coordination_only:
        return {}
    outputs = {}
    for event in runtime.log.query(type="tool_result", worker_id=worker.id):
        if event.get("passed") and (receipt := event.get("delivery_command")):
            outputs.update(receipt.get("outputs", {}))
    return outputs


def retained_builds(runtime, parent, changed, previous, checkout, *, target=None):
    """Keep only proven build bytes. Documentation is never a source of package proof."""
    if not runtime.wf.workers[parent.template].coordination_only:
        return []
    commit, _, _, latest = _history(runtime, parent, ())
    if commit != previous or not latest:
        return []
    try:
        current = target or runtime.worktree_factory.revision(checkout)
        scripts = {c["script"] for c in (parent.check_scope or {}).get("checks", [])}
        return carry_builds(checkout, previous, changed, latest.values(), current, verified_checks=scripts)
    except (OSError, RuntimeError, ValueError, SubprocessError):
        return []


def legacy_candidates(runtime, worker, args):
    """Older manifests represent commands with no declared outputs as plain argv."""
    for child in list(runtime.workers.values()):
        report = child.report
        if (child.parent_id != worker.id or not report or report.verdict != "PASS"
                or args["command"] not in report.delivery_commands or not report.check_receipt):
            continue
        tree = (child.dispatch_preflight or {}).get("slice_checkout")
        if tree:
            for file, digest in report.check_receipt.get("candidate_files", {}).items():
                path = Path(file)
                if path.is_relative_to(tree):
                    yield path.relative_to(tree).as_posix(), digest


def before_delivery(runtime, worker, args):
    if args.get("observe_outputs"):
        return {}
    return signed_archives(runtime.workspace.root, legacy_candidates(runtime, worker, args))


def finish_delivery(runtime, plan, args, result, execution, originals, refresh=None):
    receipt = plan.receipt(args, result, execution)
    if plan.seed:
        return finish_seed(runtime, plan, receipt, result)
    if plan.project_entry:
        receipt["project_outputs"] = args["observe_outputs"]
    if refresh:
        return refresh.finish(runtime.workspace.root, runtime.worktree_factory, receipt, result)
    if (delivery_succeeded(receipt) and not receipt["outputs"]
            and locked_install(receipt["argv"]) and receipt["argv"][0] == "npm"):
        marker = file_fingerprints(runtime.workspace.root, ["node_modules/.package-lock.json"])
        if marker:
            receipt["setup_marker"] = marker
    if delivery_succeeded(receipt) and (receipt["outputs"] or receipt.get("setup_marker")):
        try:
            root = runtime.workspace.root
            head = runtime.worktree_factory.revision(root)
            entry = next(c for c in plan.commands if c.argv == tuple(receipt["argv"]))
            if entry.inputs:
                receipt["inputs"] = list(entry.inputs)
            if head == plan.commit and (proof := build_signature(root,head,entry.argv,entry.inputs)):
                receipt["input_sha256"] = proof
            if head != plan.commit:
                receipt["observed_head"] = head
        except (OSError, RuntimeError, ValueError, SubprocessError):
            pass
    if receipt["missing"]:
        result += "\n未核验到声明的交付文件或非空目录：" + "、".join(receipt["missing"])
    if originals and receipt["exit_code"] == 0:
        if saved := keep_signed_archives(runtime.workspace.root, originals, runtime.log):
            receipt["rebuilt"] = saved
            result += "\n重建仅改变包内时间，已另存重建产物并保留签收版本：" + "、".join(saved)
    return result, receipt


def _can_check_output(root, command):
    if not _checkable(command.argv) or package_invocation(command.argv):
        return False
    try:
        return all(ordinary_project_file(root, Path(path)) for path in command.outputs)
    except (OSError, RuntimeError, ValueError):
        return False


def delivery_plan(runtime, worker):
    """Project current offers and results from the same journal, including after a restart."""
    if not worker or not (worker.dispatch_preflight or {}).get("integration_base"):
        return DeliveryPlan()
    retired = replaced_work(runtime)
    owners = {c.id:c for c in list(runtime.workers.values())
              if c.parent_id == worker.id and c.id not in retired and can_offer_commands(runtime, c)}
    commit, merged, accepted, results = _history(runtime, worker, owners)
    if not commit:
        return DeliveryPlan(pending=INTEGRATION_GAP)
    covered = rechecked_work(runtime, worker)
    waiting = False
    missing = []
    for ident, child in owners.items():
        if ident in covered:
            continue
        if (child.status == "done" and ident not in getattr(runtime, "_followups", {}) and child.report
                and child.report.verdict == "PASS" and child.report.slice_revision.get("head") in merged):
            accepted[ident] = _update_offers(accepted.get(ident, ()), child.report.delivery_commands)
        else:
            waiting = True
            if ident not in getattr(runtime, "_followups", {}) and child.status in ("failed", "interrupted", "killed"):
                missing.append(ident)
    outstanding = tuple(missing)
    reminder = ("未完成的原需求负责人：" + "、".join(missing) +
                "。用 send 补齐原任务；另发相似需求不会替代旧回执。") if missing else ""
    if not accepted:
        return DeliveryPlan(commit=commit, work_pending=waiting, outstanding=outstanding, pending=reminder)
    own = accepted.get(worker.id, ())
    updated = {_argv(c) for c in own if results.get(_argv(c))}
    commands = [*own, *(c for ident in owners for c in accepted.get(ident, ()) if _argv(c) not in updated)]
    # A previous test remains callable on the new commit. Only the current
    # offer and promised outputs are mandatory. Never reuse its old result.
    required = {_argv(c) for child in owners.values() if child.report
                for c in child.report.delivery_commands}
    required.update(_argv(c) for c in own)
    root = runtime.workspace.root
    if (runtime.wf.workers[worker.template].defer_acceptance and not (root/"node_modules").is_dir()
            and (install := project_install(root))):
        if not any(tuple((c["command"] if isinstance(c,dict) else c)[:2]) == install[:2] for c in commands):
            # Discovering a lockfile makes setup available. Only a current
            # implementer's explicit handoff can make it a required delivery.
            commands.insert(0, list(install))
    if not commands:
        return DeliveryPlan(commit=commit,work_pending=waiting, outstanding=outstanding, pending=reminder)
    try:
        commands = merged_commands(commands)
    except ValueError as exc:
        names = "、".join(ident for ident in owners if accepted.get(ident))
        return DeliveryPlan(commit, work_pending=waiting, outstanding=outstanding, pending=f"交付命令声明冲突（{exc}）。请用 send 让 {names} 核对冲突的声明。")
    if NPM_INSTALL[:2] in required and any(c.argv == NPM_INSTALL for c in commands):
        required.add(NPM_INSTALL)
    strict = strict_commit(getattr(worker, "check_scope", None)) or any("--strict-commit" in c.argv for c in commands)
    verified, todo, reusable, origins, records = {}, [], {}, {}, {}
    directories = {}
    for entry in commands:
        if entry.preview or (not entry.outputs and entry.argv not in required and entry.argv not in results):
            continue
        receipt = results.get(entry.argv)
        if receipt and (marker := receipt.get("setup_marker")) and file_fingerprints(root, list(marker)) != marker:
            receipt = None
        if receipt and receipt.get("outputs") and not same_declaration(receipt,entry):
            receipt = None
        if receipt and (receipt.get("verify_payload") or strict and stale_record(receipt, commit)):
            records[entry.argv] = receipt
            todo.append(entry)
            continue
        if receipt and receipt.get("scoped_check"):
            # Only the exact command in the current integration check may attest
            # its declared outputs. An unrelated test cannot vouch for a package.
            hashes = receipt["candidates"]
        else:
            hashes = (receipt or {}).get("outputs", {})
        groups = (receipt or {}).get("directories", {})
        names = [name for path in entry.outputs for name in groups.get(path, (path,))]
        if not receipt or not set(names) <= hashes.keys():
            todo.append(entry)
        else:
            directories.update(groups)
            verified.update((name, hashes[name]) for name in names)
            if entry.outputs and receipt.get("input_sha256") and not locked_install(entry.argv):
                origins[entry.argv] = receipt.get("built_at", receipt.get("commit",commit))
                reusable[entry.argv] = ScopedCommand(entry.argv, tuple((name,hashes[name]) for name in names))
    plan = DeliveryPlan(commit, commands, work_pending=waiting, outstanding=outstanding, origins=origins,
                        pending=reminder, output_proofs=verified, reusable=reusable, records_pending=records,
                        directories=directories,
                        producers_pending=tuple(c for c in todo if c.outputs and not locked_install(c.argv)))
    if not todo:
        return plan
    phase = "整合尚有子项，先准备依赖和就绪检查，最终打包等构建输入稳定。" if waiting else ""
    if records:
        phase += "严格验收需当前提交的发布记录。原样执行发布命令，可独立核对记录时仅重跑记录步骤。"
    if locked_install(todo[0].argv):
        phase += "先完成锁定安装，再构建、打包和验包。重装会使之前的构建证据失效。"
    pending = reminder + phase + f"整合提交 {commit} 待执行的交付命令为 {json.dumps([c.argv for c in todo], ensure_ascii=False)}。"
    checks = tuple(c.argv for c in todo if c.argv not in results and _can_check_output(root, c))
    if checks:
        pending += (f"检查 {json.dumps(checks,ensure_ascii=False)} 如已纳入同参数的 run_checks，"
                    "可在其余命令通过后直接执行整合检查。检查须覆盖已有生成物并保持其内容不变。")
    pending += "其余命令逐条传给 bash。失败交回原负责人修复。"
    pending += available_commands(entry for entry in commands if entry not in todo)
    return replace(plan, pending=pending, checkable=checks if not missing and len(checks)==len(todo) else ())


def available_commands(entries):
    commands = [entry.argv for entry in entries if not entry.preview]
    if not commands:
        return ""
    return f"\n当前另可按需执行的命令数组：{json.dumps(commands, ensure_ascii=False)}。已有有效回执时不用重复执行。"


def delivery_command_spec(*, managed=False):
    spec = scoped_command_spec()
    spec["function"]["description"] = (
        "主控只能在整合根原样执行 wait 交回且当前仍获准的命令数组。"
        "构建后用同一入口启动交付的托管预览。失败时将命令和原始错误交给原负责人修复。")
    spec["function"]["parameters"]["properties"]["timeout_seconds"] = {
        "type":"number", "exclusiveMinimum":0, "default":DEFAULT_CHECK_TIMEOUT}
    if managed:
        spec["function"]["description"] = (
            "主控执行已有项目入口的参数数组。空项目首派前可 npm init -y 或 pnpm init，再按包名安装依赖。"
            "有锁时 npm ci 或 pnpm install --frozen-lockfile。合入后执行项目构建、打包和验包脚本或 wait 给出的入口。"
            "仅交付所需格式，不能执行内联代码。")
        spec["function"]["parameters"]["properties"]["observe_outputs"] = {
            "type": "array", "items": {"type": "string"}, "minItems": 1,
            "description": "项目打包入口首次运行列出生成物相对路径，已登记的命令沿用原输出。"}
    return spec


def pending_delivery_problem(runtime, worker):
    if getattr(runtime.wf.workers.get(worker.template), "coordination_only", False):
        plan = delivery_plan(runtime, worker)
        if plan.pending:
            return plan.pending
        expected = plan.output_proofs
        if issue := plan.candidate_problem(runtime.workspace.root):
            return issue + "执行 run_checks({}) 核对。"
        if expected and worker.check_receipt and not expected.items() <= worker.check_receipt.candidates.items():
            return "整合回执尚未覆盖全部本轮交付文件。请用 run_checks({}) 核对扩展后的候选，再由独验复核。"
    return ""


def delivery_command_problem(runtime, worker, args, plan):
    timeout = args.get("timeout_seconds", DEFAULT_CHECK_TIMEOUT)
    if type(timeout) not in (float, int) or not 0 < timeout < float("inf"):
        return "timeout_seconds 须为有限的正数。"
    if args.get("command") == list(NPM_INSTALL[:2]) and any(c.argv == NPM_INSTALL for c in plan.commands):
        args["command"] = list(NPM_INSTALL)
    entry = match_scoped_command(plan.commands, {k: v for k, v in args.items() if k != "timeout_seconds"})
    if not entry:
        if not plan.commands and plan.pending:
            return plan.pending
        return ("主控只能用已合入的项目交付入口或 wait 返回的 delivery_commands 参数数组。"
                "需要改代码时请交回对应需求负责人。" + available_commands(plan.commands))
    root = worker_root(worker, runtime.workspace)
    if not runtime.worktree_factory or root != runtime.workspace.root or worker.scope:
        return "交付命令须在本轮整合根执行。"
    incremental = plan.commit if plan.work_pending else None
    setup = locked_install(entry.argv) and not (entry.outputs or entry.preview)
    if problem := before_integration(runtime, worker, incremental_commit=incremental, setup_only=setup):
        return problem
    try:
        check_output_paths(root, entry.outputs)
        if not plan.seed and not existing_project_command(root, entry.argv, allow_script_args=True):
            return "合入后交付入口已改变，请原负责人修复。"
        args.setdefault("timeout_seconds", timeout)
        if entry.preview:
            args["preview"] = entry.preview.to_config()
        if entry.outputs:
            if blocked := command_output_problem(root, entry, runtime.guard, worker.scope, allow_directory=True):
                return f"无法写入交付文件 {blocked[0]}，{blocked[1]}"
            args["observe_outputs"] = list(entry.outputs)
    except (OSError, RuntimeError, ValueError, SubprocessError) as exc:
        return f"无法核验交付入口，{exc}"
    return ""
