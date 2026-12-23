"""Project tool observations into the next prompt, leaving journal receipts intact."""

import json
import re
from hashlib import sha256

from ..command_result import shell_receipt
from ..text import TOOL_RESULT_CONTEXT_CHARS, clip_text
from .context_archive import result_ref
from .context_ranges import exchanges
from .report_read import worker_report_context


def _numbered_read(text):
    """Keep source bytes and range anchors without paying for a label on every line."""
    if len(text) < 600 or not re.match(r"^ *\d+ \| ", text):
        return text
    output = []
    group: list[tuple[str, str]] = []
    start = 0

    def flush():
        if len(group) > 1:
            output.append(f"[L{start}–L{start + len(group) - 1}]\n")
            output.extend(body for original, body in group)
        elif group:
            output.append(group[0][0])
        group.clear()

    for line in text.splitlines(keepends=True):
        match = re.match(r"^ *(\d+) \| ", line)
        if not match:
            flush()
            output.append(line)
            continue
        number = int(match[1])
        if len(group) == 16 or number != start + len(group):
            flush()
        if not group:
            start = number
        group.append((line, line[match.end() :]))
    flush()
    return "".join(output)


def tool_context(call, result, *, recoverable=False):
    # Receipts mix labels with exact case keys, paths, commands and observations.
    # Tool names are projected in host-owned help, never in these bytes.
    name = call["name"]
    if name in ("read_worker_report", "inspect"):
        return worker_report_context(result, TOOL_RESULT_CONTEXT_CHARS)
    if name in ("page_interact", "browser") and result.startswith("{"):
        head, sep, suffix = result.partition("\n")
        try:
            data = json.loads(head)
            if isinstance(data, dict) and (rendered := data.pop("rendered", None)) is not None:
                if isinstance(rendered, dict) and rendered.get("entry"):
                    data["entry"] = rendered["entry"]
                result = json.dumps(data, ensure_ascii=False, separators=(",", ":")) + sep + suffix
        except ValueError:
            pass
    if name == "bash" and result.startswith("$ "):
        try:
            args = json.loads(call["arguments"])
        except (ValueError, TypeError):
            args = None
        receipt = shell_receipt(args.get("command"), {"result": result}) if isinstance(args, dict) else None
        if receipt:
            output=receipt["output"]
            head,mark,rest=output.rpartition("\n@@COMMAND_OBSERVATIONS ")
            if mark:
                raw,sep,tail=rest.partition("\n")
                try:
                    observations=json.loads(raw)
                    if isinstance(observations,list) and all(isinstance(row,dict) for row in observations):
                        # Drop repeated excerpts only. Keep line counts, actual exit and filtered diagnostics.
                        for row in observations:
                            if row.get("source")=="command":
                                for key in ("stdout_first","stderr_first","stdout_diagnostic","stderr_diagnostic"):
                                    if isinstance(row.get(key),str) and row[key] in head:
                                        row.pop(key)
                        details=json.dumps(observations,ensure_ascii=False,separators=(",",":"))
                        output=head+(mark+details if details else "")+sep+tail
                except ValueError:
                    pass
            result = f"cwd={receipt['cwd']}\nexit={receipt['exitCode']}\n{output}"
    if not recoverable:
        result = clip_text(result, TOOL_RESULT_CONTEXT_CHARS, "工具结果")
    return _numbered_read(result) if name == "read" else result


def result_reference(worker, name, result, status):
    if (
        len(result) <= 1600
        or status.get("program_id")
        or status.get("delivery_command")
        or status.get("preview")
        or result.startswith("@@IMAGE:")
    ):
        return None
    if name in {"read", "glob", "grep", "bash", "run_code"} and status.get("action_result") == "passed":
        # Keep machine-readable text intact when it already fits the normal context window.
        if name == "read" and result.startswith(("{", "[")) and len(result) <= TOOL_RESULT_CONTEXT_CHARS:
            return None
        return result_ref(worker.id, result)
    if (
        name in {"bash", "run_checks"}
        and status.get("action_result") in {"command_failed", "check_failed", "expected_negative"}
        and len(result) > TOOL_RESULT_CONTEXT_CHARS
    ):
        return result_ref(worker.id, result)
    return None


def shorten(text, limit, ref):
    marker = f'\n… 已裁剪，原文用 compress({{"result":"{ref}","offset":0}}) 回查 …\n'
    left = (limit - len(marker)) * 2 // 3
    right = limit - len(marker) - left
    return text[:left] + marker + text[-right:]


def record_pruned(runtime, worker, call, receipt, before, after, reason):
    runtime.log.append(
        "tool_result_pruned",
        worker_id=worker.id,
        delivery=worker.delivery,
        tool=call["name"],
        tool_call_id=call["id"],
        reason=reason,
        chars_before=len(before),
        chars_after=len(after),
        **({"result_ref": receipt["result_ref"]} if receipt.get("result_ref") else {}),
    )
    return after


def prune_current(runtime, worker, call, content, receipt):
    ref = receipt.get("result_ref")
    if not ref:
        return content
    keep_diagnostic = receipt.get("action_result") != "passed"
    limit = TOOL_RESULT_CONTEXT_CHARS if keep_diagnostic else 8000
    if len(content) > limit:
        shortened = shorten(content, limit, ref)
        content = record_pruned(runtime, worker, call, receipt, content, shortened, "oversized")
    if not keep_diagnostic and len(content) > 1600:
        tracked = worker.compression.setdefault("prunable", {})
        tracked[_key(call["id"], content)] = ref
        if len(tracked) > 128:
            tracked.pop(next(iter(tracked)))
    return content


def _key(call_id, text):
    return sha256((call_id + "\0" + text).encode("utf8", "replace")).hexdigest()[:24]


def context_fill(worker, chars, limit):
    """Window fraction, including the most recent provider measurement when available."""
    return (worker.last_prompt_tokens * 4 or chars) / limit if limit else 0


def prune_history(runtime, worker, messages, chars, limit):
    """Batch old text cuts at pressure boundaries. Never split exchanges or touch the last three."""
    tracked = worker.compression.get("prunable")
    if not tracked or context_fill(worker, chars, limit) < 0.65:
        return chars
    groups = list(exchanges(messages, worker.compression))
    changes = []
    live = {}
    for index, group in enumerate(groups):
        if not group.complete:
            continue
        for pos in range(group.start + 1, group.stop):
            row = messages[pos]
            content = row.get("content")
            if not isinstance(content, str) or len(content) <= 1600:
                continue
            key = _key(row["tool_call_id"], content)
            if ref := tracked.get(key):
                if index >= len(groups) - 3:
                    live[key] = ref
                else:
                    changes.append((pos, ref, shorten(content, 1200, ref)))
    savings = sum(len(messages[pos]["content"]) - len(text) for pos, _, text in changes)
    if not changes or (chars <= limit and savings < min(24_000, limit // 24)):
        return chars
    for pos, _, text in changes:
        messages[pos] = {**messages[pos], "content": text}
    worker.compression["prunable"] = live
    worker.snapshot_offset = -1
    if worker.last_prompt_tokens:
        worker.last_prompt_tokens = max(0, worker.last_prompt_tokens - savings // 4)
    runtime.log.append(
        "tool_history_pruned",
        worker_id=worker.id,
        delivery=worker.delivery,
        count=len(changes),
        result_refs=[ref for _, ref, _ in changes],
        chars_before=chars,
        chars_after=chars - savings,
    )
    return chars - savings
