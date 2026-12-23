"""Validate model-owned report input and preserve it for one correction."""
import json
import re

from ..check_evidence import unique_keys
from ..primitives.check_receipt import check_receipt_view, report_state_names
from ..primitives.report_read import PROPOSED_ENTRY
from ..primitives.types import Report
from ..secrets_runtime import redact_secrets
from .command_scope import parse_command_scope
from .delivery.delivery_commands import (
    can_offer_commands,
    handoff_problem,
    normalize_delivery_commands,
)
from .integration import carry_handoffs, integration_handoff_problem, local_handoff_scope
from .report_cases import case_report_problem, normalize_case_report
from .workflow_gates import deferred_acceptance, development_checks

REPORT_FIELDS = frozenset({
    "summary", "verdict", "artifacts", "decisions", "unresolved", "evidence", "contracts_used",
    "include_check_receipt", "case_results", "review_commit", "source_commit", "delivery_commands", "integration_required",
})


def report_input_problem(args: object, *, draft=False) -> str:
    if not isinstance(args, dict):
        return "错误：report 参数必须是 JSON 对象"
    unknown = set(args) - REPORT_FIELDS
    if "slice_exclusions" in unknown:
        return "错误：report 不接收 slice_exclusions。用 wait 合入直属需求，有冲突时用 send 将修复交回原负责人。"
    if unknown:
        return f"错误：report 未知字段 {', '.join(sorted(str(k) for k in unknown))}；直接传报告字段，不要嵌套 arguments"
    if not isinstance(args.get("summary"), str) or not args["summary"].strip():
        return "错误：report.summary 必须是非空字符串"
    if (not draft or "verdict" in args) and args.get("verdict") not in ("PASS", "FAIL"):
        return "错误：report.verdict 只接受 PASS / FAIL。可继续时先完成工作，确实受阻时用 FAIL 写明未完成项与恢复条件。"
    if "include_check_receipt" in args and type(args["include_check_receipt"]) is not bool:
        return "错误：report.include_check_receipt 必须是布尔值"
    if "integration_required" in args:
        targets = args["integration_required"]
        if not isinstance(targets, dict) or any(
                not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip()
                for k, v in targets.items()):
            return "错误：integration_required 请按主需求验收项原名填写待联调的入口与预期。"
    if "source_commit" in args:
        claim = args["source_commit"]
        if not isinstance(claim, str) or not re.fullmatch(r"[0-9a-f]{7,64}", claim):
            return "错误：report.source_commit 必须是实际候选的 7 至 64 位小写十六进制提交号。"
    for field in ("artifacts", "decisions", "unresolved", "evidence"):
        if field not in args:
            continue
        value = args[field]
        if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
            return f"错误：report.{field} 必须是非空字符串组成的数组（允许空数组）"
    if "contracts_used" in args:
        used = args["contracts_used"]
        if not isinstance(used, dict) or any(
            not isinstance(key, str) or not key.strip() or type(version) is not int or version < 1
            for key, version in used.items()
        ):
            return "错误：report.contracts_used 必须是 {契约名: 正整数版本} 对象"
    return ""


def report_candidate(worker, args):
    paths = [*worker.artifacts, *args.get("artifacts", [])]
    merged = list(dict.fromkeys(path.replace("\\", "/") if path.startswith(("artifacts/", "artifacts\\"))
                                else path for path in paths))
    return Report.from_dict({**args, "summary": args["summary"].strip(),
                             "artifacts": merged, "status": "done", "source_commit": ""}, worker.id)


def normalize_report(worker, args, *, deferred):
    """Only unwrap a single explicit envelope. The normal report gates still apply."""
    if set(args) == {"arguments"}:
        fields = args["arguments"]
        if isinstance(fields, str) and deferred:
            try:
                fields = json.loads(fields, object_pairs_hook=unique_keys)
            except (ValueError, RecursionError):
                return args
        if deferred and fields == {} and worker.report_draft:
            return {}
        if isinstance(fields, dict) and (fields.get("verdict") == "FAIL"
                or fields.get("verdict") == "PASS" and (deferred or not fields.get("unresolved"))):
            args = fields
    return normalize_case_report(worker, args)


def _case_braces(raw, error, names):
    """Only remove surplus opening braces at parser errors before distinct frozen case names."""
    corrected = set()
    while raw[error.pos:error.pos + 1] == "{" and error.msg.startswith("Expecting property name"):
        pos = error.pos
        tail = raw[pos + 1:]
        key, _ = json.JSONDecoder().raw_decode(tail.lstrip())
        if not isinstance(key, str) or key not in names or key in corrected:
            return None
        corrected.add(key)
        raw = raw[:pos] + tail
        try:
            fields = json.loads(raw, object_pairs_hook=unique_keys)
        except json.JSONDecodeError as exc:
            error = exc
            continue
        cases = fields.get("case_results") if isinstance(fields, dict) else None
        return fields if isinstance(cases, dict) and corrected <= cases.keys() else None
    return None


def recover_report_draft(worker, raw, error):
    """Keep a complete draft after a known syntax repair. Never reuse the verdict."""
    if worker.report_draft or not isinstance(error, json.JSONDecodeError):
        return None
    pos = error.pos
    if pos == len(raw):
        repaired = raw + "}"
    elif raw[pos] == "]":
        repaired = raw[:pos] + "}" + raw[pos + 1:]
    elif raw[pos] == "{" and error.msg.startswith("Expecting property name"):
        repaired = None
    elif raw[pos] == "\\" and error.msg == "Invalid \\escape":
        repaired = raw[:pos] + "\\" + raw[pos:]
    elif (raw[pos] == '"' and error.msg.startswith("Expecting ',' delimiter")
          and raw[:pos].rstrip().endswith(("}", "]"))):
        repaired = raw[:pos] + "," + raw[pos:]
    else:
        return None
    try:
        fields = (_case_braces(raw, error, report_state_names(worker)) if repaired is None
                  else json.loads(repaired, object_pairs_hook=unique_keys))
    except (ValueError, RecursionError):
        return None
    if not isinstance(fields, dict):
        return None
    cases = fields.get("case_results")
    if isinstance(cases, dict):
        # A missing closing brace can leave trailing report lists inside
        # case_results. Never replace an existing field or a declared case.
        misplaced = {"evidence", "artifacts", "unresolved", "decisions"} - report_state_names(worker)
        for name in misplaced & cases.keys():
            if name in fields or not isinstance(cases[name], list):
                return None
            fields[name] = cases.pop(name)
    if report_input_problem(fields):
        return None
    fields.pop("verdict")
    return fields


def _nested_entry_suggestion(runtime, worker, template, args):
    """Leaf entry suggestions are report text only, never coordinator permissions."""
    proposed = args.get("delivery_commands")
    if (not proposed or not development_checks(runtime.wf, template) or can_offer_commands(runtime, worker)
            or not worker.parent_id or not (owner := runtime.workers.get(worker.parent_id))
            or not runtime.wf.workers[owner.template].implementation_worktree):
        return
    try:
        entries = parse_command_scope(proposed)
    except ValueError:
        return
    if any(entry.reuse_outputs for entry in entries):
        return
    text = PROPOSED_ENTRY + json.dumps([entry.argv for entry in entries], ensure_ascii=False)
    args["evidence"] = list(dict.fromkeys([*args.get("evidence", []), redact_secrets(text)]))
    args.pop("delivery_commands")


def save_report_draft(worker, args, problem, reason, *, blocker=None):
    previous = worker.report_draft
    worker.report_draft = {
        "report": report_candidate(worker, args).to_dict(), "problem": problem, "reason": reason,
        "report_only": previous.get("report_only") or reason == "artifact_reference",
        "correction_used": bool(previous.get("correction_used")),
        "include_check_receipt": args.get("include_check_receipt", False),
    }
    if "source_commit" in args:
        worker.report_draft["expected_source_commit"] = args["source_commit"]
    if blocker is not None:
        worker.report_draft["blocker"] = blocker


def _supplement(worker, args):
    draft = worker.report_draft
    if draft.get("reason") != "pending":
        return dict(args)
    saved = _draft_fields(draft)
    if "summary" in args and "verdict" in args:
        if "integration_required" in saved:
            args = {"integration_required": saved["integration_required"], **args}
        # A rewritten summary must not silently remove a promised build after a
        # failed preflight. A corrected offer still supersedes the whole command list.
        commands = saved.get("delivery_commands")
        outputs = [c for c in commands if isinstance(c, dict) and (
            c.get("outputs") or c.get("preview"))] if isinstance(commands, list) else []
        if outputs and args["verdict"] == "PASS":
            return {"delivery_commands": outputs, **args}
        return dict(args)
    if isinstance(args.get("case_results"), dict) and isinstance(saved.get("case_results", {}), dict):
        # A misspelled case can only be recognized as supplementary once the
        # correction and the earlier observations are considered together.
        combined = {**saved.get("case_results", {}), **args["case_results"]}
        return normalize_case_report(worker, {**saved, **args, "case_results": combined})
    return {**saved, **args}


def receive_report(runtime, worker, template, args, finalize):
    """A saved submission can be supplemented. Only finalize can close the Worker."""
    if not deferred_acceptance(getattr(runtime, "wf", None)) or not isinstance(args, dict):
        if isinstance(args, dict) and "integration_required" in args:
            return "错误：当前工作流未启用子项联调交接。"
        return finalize(worker, template, args)
    if args.get("delivery_commands") == []:
        # No extra entry points. Preserve prior promises when supplementing a draft.
        args = {key: value for key, value in args.items() if key != "delivery_commands"}
    args = _supplement(worker, args)
    normalize_delivery_commands(args)
    # Old handoff metadata never grants authority to skip the independent review.
    args.pop("review_commit", None)
    missing_verdict = "verdict" not in args
    fields = args
    if template.self_repair and args.get("verdict") == "FAIL" and "blocker" in args:
        fields = {k: v for k, v in args.items() if k != "blocker"}
    if problem := report_input_problem(fields, draft=missing_verdict):
        return problem
    carry_handoffs(runtime, worker, template, args)
    if not missing_verdict and args["verdict"] != "PASS":
        args.pop("include_check_receipt", None)
        args.pop("source_commit", None)
        args.pop("delivery_commands", None)
    else:
        _nested_entry_suggestion(runtime, worker, template, args)
    save_report_draft(worker, args, "", "pending")
    issues = []
    if problem := integration_handoff_problem(runtime, worker, template, args.get("integration_required")):
        issues.append(problem.removeprefix("错误："))
    if missing_verdict:
        issues.append("请核对草稿并明确补交 verdict（PASS 或 FAIL），不必重写正文")
    if args.get("verdict") == "PASS":
        if args.get("unresolved") and (template.coordination_only or template.dispatch_acceptance == "review"):
            issues.append("独验和最终签发不能同时填 PASS 和 unresolved。逐项核对用户原始要求。"
                          "缺陷用 failed，缺证据用 unverified，报 FAIL 并交给原负责人补齐。"
                          "仅当实现已接通且用户豁免环境实测时，把实现证据和免测范围写入 evidence，"
                          "明确补交 unresolved=[]。不能把缺失功能改称免测。")
        local = local_handoff_scope(runtime, worker, template, args)
        if problem := case_report_problem(worker, args, local_handoff=local):
            issues.append(problem.removeprefix("错误："))
            if args.get("integration_required"):
                issues.append("待联调仅适用于本树已有通过回执、检查名或 covers 对应原目标的非图像项。"
                              "实际失败不能转为待联调。")
        if problem := handoff_problem(runtime, worker, args):
            issues.append(problem.removeprefix("错误："))
        if development_checks(runtime.wf, template) and not check_receipt_view(worker):
            example = "run_checks({})" if worker.check_scope else (
                'run_checks({"checks":[{"name":"自测","script":"已存在的测试脚本路径"}],'
                '"candidate_files":["被测文件路径"]})')
            issues.append("缺少当前文件的通过回执，请在本工作树用 run_checks 自测，可在提交前运行。"
                          f"调用 {example}。这是独立工具，bash 的退出码不能代替该回执。")
    if not issues:
        result = finalize(worker, template, args)
        if worker.report is not None or worker.pending_repair and not worker.report_draft:
            return result
        issues.append(result.removeprefix("错误："))
    problem = redact_secrets("\n".join(issues))
    draft = worker.report_draft
    draft.update(reason="pending", problem=problem, report_only=False)
    if missing_verdict:
        draft["report"].pop("verdict", None)
    runtime.log.append("report_pending", worker_id=worker.id, delivery=worker.delivery,
                       summary=redact_secrets(args["summary"][:400]), missing=problem)
    return (f"报告已收下，尚未签收。待补内容如下。\n{problem}\n"
            "保留了原报告。用 report 补交缺失字段，完成操作后可用 report({}) 重新核对。"
            "同时提交 verdict、summary 和完整结果可重填报告。"
            "确实无法继续时可提交 FAIL 和 unresolved。")


def record_report_problem(runtime, worker, reason, **detail):
    # An implementation draft is pending, not a rejected sign-off attempt.
    if deferred_acceptance(getattr(runtime, "wf", None)) and development_checks(
            runtime.wf, runtime.wf.workers[worker.template]):
        return
    runtime.log.append("report_rejected", worker_id=worker.id, reason=reason, **detail)


def _draft_fields(draft):
    saved = {key: value for key, value in draft["report"].items() if key in REPORT_FIELDS - {"source_commit"}}
    if draft.get("include_check_receipt"):
        saved["include_check_receipt"] = True
    if expected := draft.get("expected_source_commit"):
        saved["source_commit"] = expected
    if "blocker" in draft:
        saved["blocker"] = draft["blocker"]
    return saved


def restore_report_input(worker, args):
    draft = worker.report_draft
    if draft.get("reason") != "artifact_reference" or not isinstance(args, dict) or set(args) != {"artifacts"}:
        return args
    return {**_draft_fields(draft), **args}
