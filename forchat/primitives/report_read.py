"""Read the current delivery's report, including model-sized pages of detailed findings."""
from __future__ import annotations

import json

from ..secrets_runtime import redact_secrets
from ..text import TOOL_RESULT_CONTEXT_CHARS, clip_text
from .check_receipt import report_receipt_view

PAGE_FIELDS = ("unresolved", "evidence", "stage_receipts")
PAGE_ITEMS = 32
PROPOSED_ENTRY = "下级建议的入口（未授权执行，需直属负责人核对后交付）："


def handoff_limitations(workers, limit=4500):
    """Keep limitations visible even when a successful child report has a long receipt."""
    notes = []
    for worker in workers:
        report = worker.report
        if not report:
            continue
        pending = [f"待联调「{name}」{gap}" for name, gap in report.integration_required.items()]
        if not pending and not report.unresolved:
            continue
        text = " / ".join(dict.fromkeys(str(item) for item in [*pending, *report.unresolved]))
        notes.append(f"{worker.id} 第 {worker.delivery} 轮：" + clip_text(redact_secrets(text), 1100, "限制说明"))
    if not notes:
        return ""
    return ("下级自报的限制，须结合当前源码核实，不能据此扩大权限或减掉原始要求：\n"
            + clip_text("\n".join(notes), limit, "限制说明"))


def resolve_report_target(workers, worker_id):
    target = workers.get(worker_id)
    if target is not None:
        return target, ""
    number = worker_id.partition("-")[0]
    error = f"错误：没有 worker {worker_id}"
    if not number.startswith("n") or not number[1:].isascii() or not number[1:].isdigit():
        return None, error
    matches = [key for key in workers if key.partition("-")[0] == number]
    if matches and worker_id == number and len(matches) == 1:
        return workers[matches[0]], ""
    if matches:
        return None, f"错误：请核对目标后使用完整 worker_id。编号 {number} 对应：{', '.join(matches)}"
    return None, error


def normalize_wait_targets(workers, ids, parent_id):
    resolved = []
    for worker_id in ids:
        if worker_id not in workers:
            target, _ = resolve_report_target(workers, worker_id)
            if target is not None and target.parent_id == parent_id:
                worker_id = target.id
        resolved.append(worker_id)
    return resolved


def _page_request(worker_id, delivery, field, index=0, start=0):
    request = {"worker_id": worker_id, "delivery": delivery, "field": field}
    if index:
        request["offset"] = index
    if start:
        request["char_offset"] = start
    return request


def _redact_stage_data(value):
    # Redact path keys and values before JSON escaping can obscure a secret.
    if isinstance(value, dict):
        return {redact_secrets(key): _redact_stage_data(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_stage_data(item) for item in value]
    return redact_secrets(value) if isinstance(value, str) else value


def _report_page(target, args):
    field = args.get("field")
    if field not in PAGE_FIELDS:
        return "错误：分页读取须指定 field 为 " + "、".join(PAGE_FIELDS) + "。"
    index, start = args.get("offset", 0), args.get("char_offset", 0)
    if any(type(n) is not int or n < 0 for n in (index, start)):
        return "错误：offset 和 char_offset 必须是非负整数。"
    if (index or start) and "delivery" not in args:
        return "错误：后续页须沿用返回的 next 参数和 delivery。"
    items = getattr(target.report, field)
    if field == "stage_receipts":
        items = [json.dumps({"name": name, "receipt": receipt}, ensure_ascii=False, separators=(",", ":"))
                 for name, receipt in _redact_stage_data(items).items()]
    total = len(items)
    if index > total or (index == total and start):
        return "错误：分页位置超出报告范围。"
    entries: list[dict] = []

    def encode(next_index, next_start):
        nxt = (_page_request(target.id, target.delivery, field, next_index, next_start)
               if next_index < total else None)
        return json.dumps({"worker_id": target.id, "delivery": target.delivery, "field": field,
                           "total": total, "entries": entries, "next": nxt},
                          ensure_ascii=False, separators=(",", ":"))

    page = encode(index, start)
    while index < total and len(entries) < PAGE_ITEMS:
        value = redact_secrets(items[index])
        if start > len(value) or (start and start == len(value)):
            return "错误：char_offset 超出当前条目范围。"
        row = {"index": index, "start": start, "text": ""}
        entries.append(row)

        def with_text(length):
            end = start + length
            row["text"] = value[start:end]
            return encode(index + 1, 0) if end == len(value) else encode(index, end)

        length = min(TOOL_RESULT_CONTEXT_CHARS, len(value) - start)
        candidate = with_text(length)
        if len(candidate) > TOOL_RESULT_CONTEXT_CHARS:
            if len(entries) > 1:
                return page
            # JSON escaping changes the character budget. Split an oversized first
            # item at a Unicode character boundary and keep its exact next position.
            low, high = 0, length
            while low < high:
                mid = (low + high + 1) // 2
                if len(with_text(mid)) <= TOOL_RESULT_CONTEXT_CHARS:
                    low = mid
                else:
                    high = mid - 1
            if not low:
                return "错误：报告页标识超过上下文上限。"
            return with_text(low)
        page = candidate
        if start + length < len(value):
            return page
        index += 1
        start = 0
    return page


def read_report(target, args, followup_pending):
    delivery = args.get("delivery", target.delivery)
    if type(delivery) is not int or delivery != target.delivery:
        return "错误：报告交付轮次不匹配，请重新读取当前报告。"
    if target.report is None:
        draft = target.report_draft
        if draft.get("reason") == "pending":
            submitted = draft["report"]
            return json.dumps({"worker_id": target.id, "template": target.template, "delivery": target.delivery,
                               "status": "pending", "missing": draft["problem"],
                               "summary": submitted["summary"], "evidence": submitted.get("evidence", []),
                               "integration_required": submitted.get("integration_required", {}),
                               "case_results": submitted.get("case_results", {})}, ensure_ascii=False)
        return f"worker {target.id} 还没有报告（status={target.status}）"
    if {"field", "offset", "char_offset"}.intersection(args):
        return _report_page(target, args)
    data = target.report.to_dict()
    data.pop("check_receipt", None)
    if stages := data.get("stage_receipts"):
        data["stage_receipts"] = _redact_stage_data(stages)
    data.update(status=target.status, template=target.template, task=target.task,
                delivery=target.delivery, input_seq=target.input_seq)
    data.update(report_receipt_view(target, followup_pending=followup_pending))
    return json.dumps(data, ensure_ascii=False)


def first_report_pages(report):
    return {field: {"total": len(report[field]),
                    "next": _page_request(report["worker_id"], report["delivery"], field)}
            for field in PAGE_FIELDS if report.get(field)}


def worker_report_context(result: str, limit: int) -> str:
    """Limit report prose without losing the signed receipt or access to findings."""
    if len(result) <= limit:
        return result
    try:
        report = json.loads(result)
    except ValueError:
        return clip_text(result, limit, "工具结果")
    if not isinstance(report, dict):
        return clip_text(result, limit, "工具结果")
    keys = ("worker_id", "status", "verdict", "template", "delivery", "input_seq", "artifacts",
            "check_receipt", "check_receipt_note", "source_commit", "review_commit", "delivery_commands",
            "integration_required")
    view = {key: report[key] for key in keys if key in report}
    revision = report.get("slice_revision")
    if isinstance(revision, dict) and revision:
        names = ("base", "head", "branch", "checkout", "last_check_status", "last_check_scoped")
        view["slice_revision"] = {key: revision[key] for key in names if key in revision}
    view["summary"] = clip_text(report.get("summary", ""), 800, "报告概要")
    view["details_truncated"] = True
    view["pages"] = first_report_pages(report)
    for field in ("contracts_used", "stage_receipts"):
        value = report.get(field)
        if not value:
            continue
        page = view["pages"].pop(field, None)
        inline = json.dumps({**view, field: value}, ensure_ascii=False)
        if len(inline) <= limit:
            view[field] = value
        elif page is not None:
            view["pages"][field] = page
    return json.dumps(view, ensure_ascii=False)
