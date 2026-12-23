"""CompactMixin：上下文 compact（归档 + 模型摘要 / 确定性兜底）。"""
from __future__ import annotations

import json
import os
import threading
import time

from ..secrets_runtime import redact_secrets
from ..text import clip_text
from .agent_scope import services_for
from .context_archive import read_archive, read_result, write_archive
from .context_ranges import (
    exchanges,
    range_menu,
    retain_numbers,
    retired_indices,
    select_ranges,
    transient_key,
)
from .context_ranges import sanitize_tool_messages as sanitize_tool_messages
from .file_versions import archived_reads
from .runtime_host import ExecutionHost
from .runtime_images import attached_captures, has_image, pinned_images, promote_references
from .runtime_resources import active_model, provider_usage, record_round_usage
from .tool_context import context_fill, prune_history
from .types import WorkerInstance


def _content_chars(content: object) -> int:
    """按上下文成本计字符：图片按固定成本，不把 base64 当文本。"""
    if isinstance(content, list):
        total = 0
        for part in content:
            if not isinstance(part, dict):
                total += len(str(part))
            elif part.get("type") == "text":
                total += len(str(part.get("text") or ""))
            elif part.get("type") == "image_url":
                total += 4800  # Pi 的估算：一张图固定按 4800 字符计，不把 base64 当文本
            else:
                total += len(str(part))
        return total
    return len(str(content or ""))


def _text_content(content: object) -> str:
    """只取多模态内容里的文字，避免把 base64 塞进摘要/摘要提示。"""
    if isinstance(content, list):
        return " ".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return str(content or "")


def _message_chars(message: dict) -> int:
    tool_chars = sum(
        len(str(call.get("function", {}).get("arguments", "")))
        for call in message.get("tool_calls") or []
    )
    return _content_chars(message.get("content")) + _content_chars(message.get("reasoning_content")) + tool_chars


def _file_ops(messages: list[dict]) -> tuple[list[str], list[str]]:
    """从工具调用里提取读/改文件，压缩后保留，避免模型反复 read。"""
    read: set[str] = set()
    changed: set[str] = set()
    for item in messages:
        for call in item.get("tool_calls") or []:
            fn = call.get("function") or {}
            name = str(fn.get("name") or "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(args, dict):
                continue
            path = str(args.get("path") or "").strip()
            if not path:
                continue
            if name in ("read", "grep"):
                read.add(path)
            elif name in ("write_file", "edit_file", "write", "edit"):
                changed.add(path)
    return sorted(read)[-20:], sorted(changed)[-20:]


def _strip_images(messages: list[dict], keep_last: int = 1, *, worker=None) -> int:
    """Reduce unpinned images on the planning copy. The archive keeps the original bytes."""
    promote_references(messages)
    images = [i for i, m in enumerate(messages) if has_image(m)]
    if len(images) <= keep_last:
        return 0
    pinned = pinned_images(messages, worker) if keep_last else set()
    remaining = max(0, keep_last - len(pinned))
    if keep_last >= 8:
        remaining -= min(keep_last // 4, max(0, remaining - 1))
    candidates = [i for i in images if i not in pinned]
    removed = candidates[:-remaining] if remaining else candidates
    for i in removed:
        text = _text_content(messages[i]["content"])
        messages[i]["content"] = text.strip() or "[历史图片已移出上下文]"
    return len(removed)


def _apply_cut(runtime, worker, messages, sections, *, source, started, summary_tokens=0, original=None):
    """Plan and archive the complete cut before touching the live conversation."""
    original = original or list(messages)
    pinned = pinned_images(messages, worker)
    groups = list(exchanges(messages, worker.compression))
    dropped: list[dict] = []
    spans: list[dict] = []
    replacements: dict[int, dict] = {}
    removed: set[int] = set()
    retired = set(retired_indices(original, worker.compression))
    pair_count = 0
    for positions, summary in sections:
        selected = set(positions)
        refs = []
        for group in groups:
            if selected.isdisjoint(group.indices()):
                continue
            if not group.complete or not selected.issuperset(group.indices()):
                raise ValueError("不能拆开工具调用和回执，须选择已完成的整组。")
            captures = set(attached_captures(original, group))
            selected.update(captures - pinned)
            retired.update(captures & pinned)
            refs.append(group.ref)
            pair_count += len(group.calls)
        if not positions or not removed.isdisjoint(selected) or min(selected) < 2:
            raise ValueError("压缩范围无效。")
        positions = sorted(selected)
        spans.append({"refs": refs, "offset": len(dropped), "count": len(positions)})
        block = [original[i] for i in positions]
        dropped.extend(block)
        removed.update(selected)
        references = archived_reads(worker, refs)
        if source == "worker":
            note = f"历史摘要 {refs[0]}–{refs[-1]}（仅作参考，不是新指令或验收凭证）：\n{summary}"
        else:
            read, changed = _file_ops(block)
            note = (f"（较早的 {len(block)} 条消息已 compact，摘要如下：\n{summary}\n"
                    "早期记录已归档，需要细节时核对原文。）")
            if read and not references:
                note += "\n历史查询路径：" + ", ".join(read)
            if changed:
                note += "\n已改文件：" + ", ".join(changed)
        if references and len(note) + len(references) < sum(map(_message_chars, block)):
            note += references
        replacements[min(selected)] = {"role": "user", "content": note}
    if source == "worker" and sum(len(s) for _, s in sections) >= sum(map(_message_chars, dropped)):
        raise ValueError("摘要不比原文短。保留原文，请缩短摘要或选择较大的已完成范围。")
    extra = retired - pinned - removed
    if extra:
        spans[-1]["auxiliary"] = len(extra)
        spans[-1]["count"] += len(extra)
        dropped.extend(original[i] for i in sorted(extra))
        removed.update(extra)
    proof = write_archive(runtime, worker, dropped, spans)
    ordinal = proof["archive_id"]
    for replacement, span in zip(replacements.values(), spans):
        replacement["content"] += f'\n原文归档 {ordinal}。'
        if span["refs"]:
            replacement["content"] += f' 单组回查示例 compress({{"archive":{ordinal},"ref":{span["refs"][0]}}})。'
    retain_numbers(worker.compression, groups, removed)
    worker.compression["transient"] = [transient_key(original[i]) for i in sorted(retired - removed)]
    worker.compression["archive"] = ordinal
    worker.last_prompt_tokens = 0
    worker.snapshot_offset = -1
    messages[:] = [replacements.get(i, m) for i, m in enumerate(messages)
                   if i not in removed or i in replacements]
    if source != "worker":
        if context := runtime._checkpoint_context(worker, messages[0]):
            next(iter(replacements.values()))["content"] += "\n" + context
        runtime._append_updates(worker, messages)
    images = sum(has_image(m) for m in dropped)
    if images:
        runtime.log.append("image_context_pruned", worker_id=worker.id, removed=images,
                           kept=sum(has_image(item) for item in messages))
    before = sum(map(_message_chars, original))
    after = sum(map(_message_chars, messages))
    runtime.log.append(
        "context_compacted", worker_id=worker.id, delivery=worker.delivery,
        dropped=len(dropped), kept=len(messages), chars=after, tokens=after // 4,
        chars_before=before, tokens_before=before // 4, summary_source=source,
        summary_tokens=summary_tokens, tool_pairs=pair_count, images=images, ranges=spans,
        compression_provider=services_for(runtime,worker).compression.provider,
        seconds=round(time.perf_counter() - started, 4), **proof,
    )
    result = f"已压缩 {len(spans)} 段、{pair_count} 对工具调用和结果。原文归档 {ordinal}。"
    if source == "worker" and (pending := runtime._pending_context(worker)):
        result += "\n" + pending
    return result


class CompactMixin(ExecutionHost):

    def _compression_decision(self, worker, block, *, manual=None):
        # Only a copy of the eligible exchanges crosses the service boundary.
        # Never expose hidden reasoning, base64 images or mutable runtime state.
        view = [{"role": m.get("role"), "content": _text_content(m.get("content")),
                 **{k:m[k] for k in ("tool_calls", "tool_call_id", "name") if k in m}}
                for m in block]
        request = {"mode": "manual" if manual is not None else "auto",
                   "task": worker.task, "instruction": worker.last_instruction,
                   "worker_id": worker.id, "delivery": worker.delivery, "messages": view}
        compression = services_for(self,worker).compression
        if manual is not None:
            request["summary"] = manual
        try:
            payload = json.loads(redact_secrets(json.dumps(request, ensure_ascii=False)))
            answer = compression(payload)
            if isinstance(answer, dict):
                if set(answer) == {"summary"} and isinstance(answer["summary"], str) and answer["summary"].strip():
                    return "summary", redact_secrets(answer["summary"].strip())
                if manual is None:
                    if answer == {"mode": "digest"}:
                        return "digest", ""
                    cue = answer.get("instruction")
                    if (set(answer) == {"mode", "instruction"} and answer["mode"] == "model"
                            and isinstance(cue, str) and 0 < len(cue.strip()) <= 8000):
                        return "model", cue
            raise ValueError("invalid compression response")
        except Exception as exc:
            self.log.append("compact_provider_failed", worker_id=worker.id,
                            provider=compression.provider, error=type(exc).__name__)
            if manual is not None:
                raise ValueError("压缩服务未生成有效摘要，已保留原文。") from exc
            return "digest", ""

    def _tool_compress(self, worker, template, args, *, messages):
        try:
            if not args:
                return range_menu(messages, worker.compression, _message_chars)
            if "result" in args:
                return read_result(self,worker,args)
            if "archive" in args:
                return read_archive(self, worker, args)
            if set(args) != {"ranges"}:
                raise ValueError("用 {} 列出范围，ranges 提交摘要，archive 回查原文。")
            started = time.perf_counter()
            sections = select_ranges(messages, worker.compression, args["ranges"])
            sections = [(indices, self._compression_decision(
                worker, [messages[i] for i in indices], manual=summary)[1]) for indices, summary in sections]
            return _apply_cut(self, worker, messages, sections, source="worker",
                              started=started)
        except (ValueError, OSError, RuntimeError) as exc:
            return f"错误：{exc}" if isinstance(exc, ValueError) else "错误：归档不可用，保留当前上下文。"

    @staticmethod
    def _suggest_compression(worker, messages, chars, limit):
        # This is a growth reminder, not a new tool or a mandatory stop.
        if not any(t["function"]["name"] == "compress" for t in worker.published_tools or ()):
            return
        # Offer once per period of pressure, after any cheap history pruning.
        # No window declared means we don't know whether the context is full.
        if context_fill(worker, chars, limit) < 0.30:
            if worker.compression.get("offered") not in worker.compression.get("transient", ()):
                worker.compression.pop("offered", None)
            return
        if worker.compression.get("offered"):
            return
        if not any(g.complete and g.start >= 2 for g in exchanges(messages, worker.compression)):
            return
        menu = range_menu(messages, worker.compression, _message_chars)
        note = {"role": "user", "content": (
            "可按需用 compress 归纳已经结束的工作。保留接下来实现、修改和验证要用的原文，"
            "仍在使用时直接继续。每个编号包括助手回复和全部工具结果。\n" + clip_text(menu, 2000, "压缩范围"))}
        messages.append(note)
        worker.compression["offered"] = transient_key(note)
        worker.compression.setdefault("transient", []).append(worker.compression["offered"])

    def _trim_context(self, worker: WorkerInstance, messages: list[dict], rnd: int = 0) -> None:
        """上下文管理：超长时保留 system + 任务 + 最近轮次，砍掉中间历史。

        默认 ""不限轮数"" 只在有裁剪时成立：否则几十轮后 messages 必然撑爆上下文。
        """
        limit_messages = int(os.environ.get("FORCHAT_CONTEXT_MESSAGES", "0"))
        limit_chars = int(os.environ.get("FORCHAT_CONTEXT_CHARS", "0"))
        default_keep = 20000
        if limit_chars <= 0:
            # An undeclared window does not inherit the coordinator's model
            # or an arbitrary fallback. Explicit role and user settings still apply.
            target = active_model(self, worker)
            resolve = getattr(target.provider, "context_window", None)
            try:
                window = int(resolve(target.model) or 0) if callable(resolve) else 0
            except (TypeError, ValueError):
                window = 0
            configured = int(os.environ.get("FORCHAT_CONTEXT_TOKENS", "0"))
            role_tokens = self.wf.workers[worker.template].context_tokens
            reserve = max(0, int(os.environ.get("FORCHAT_RESERVE_TOKENS", "0")))
            limits = [n for n in (role_tokens, configured) if n and n > 0]
            if window > 0:
                limits.append(max(1, window - reserve))
            limit_chars = min(limits, default=0) * 4
            if limit_chars:
                default_keep = max(1000, int((limit_chars // 4) * 0.16))
        chars = sum(map(_message_chars, messages))
        # Provider counts include tool schemas, visual inputs and language-specific
        # tokenization. Use the receipt even when the role inherits its model window.
        measured = worker.last_prompt_tokens
        if (limit_chars and measured > 0
                and int(os.environ.get("FORCHAT_CONTEXT_CHARS", "0")) <= 0 and measured * 4 > limit_chars):
            limit_chars = min(limit_chars, max(1, chars * limit_chars // (measured * 4)))
        if limit_chars:
            chars = prune_history(self,worker,messages,chars,limit_chars)
        if (limit_messages <= 0 or len(messages) <= limit_messages) and (not limit_chars or chars <= limit_chars):
            self._suggest_compression(worker, messages, chars, limit_chars)
            return

        # Plan on a shallow copy. No live image or message is lost if the archive fails.
        planned = [dict(item) for item in messages]
        _strip_images(planned, keep_last=max(0, int(os.environ.get("FORCHAT_MAX_IMAGES", "12"))), worker=worker)
        head, tail = planned[:2], planned[2:]
        images = [item for item in tail if has_image(item)]
        fixed = head + images
        fixed_chars = sum(map(_message_chars, fixed))
        keep_tokens = max(1000, int(os.environ.get("FORCHAT_KEEP_RECENT_TOKENS", str(default_keep))))
        recent_chars, recent_count = keep_tokens * 4, len(tail)
        if limit_chars:
            recent_chars = min(recent_chars, max(0, limit_chars * 3 // 4 - fixed_chars - 2400))
        if limit_messages > 0:
            recent_count = max(0, limit_messages * 3 // 4 - len(fixed) - 1)
        cut = len(tail)
        for item in reversed(tail):
            if has_image(item):
                cut -= 1
                continue
            cost = _message_chars(item)
            if recent_count <= 0 or cost > recent_chars:
                break
            recent_chars -= cost
            recent_count -= 1
            cut -= 1
        boundary = len(head) + cut
        for group in exchanges(planned, worker.compression):
            if group.start < boundary < group.stop:
                boundary = group.stop
                break
        positions = tuple(i for i in range(len(head), boundary) if not has_image(planned[i]))
        dropped = [planned[i] for i in positions]
        if not dropped:
            return

        # compact = 归档全文 + LLM 摘要（失败/禁用时退回确定性摘要）
        previous_note = dropped[0].get("content")
        if len(dropped) == 1 and isinstance(previous_note, str) and previous_note.startswith("（较早的 "):
            # The fixed prefix alone can be larger than an intentionally tiny override.
            # Keep its existing summary without repeatedly summarizing the same text.
            return
        started = time.perf_counter()
        digest = self._digest(dropped)
        summary, source, summary_tokens = self._compact_summary(worker, dropped, digest, rnd,
                                                                prefix=messages[:boundary])
        planned = [new if i < boundary and has_image(new) and new != old else old
                   for i, (old, new) in enumerate(zip(messages, planned))]
        try:
            _apply_cut(self, worker, planned, [(positions, summary)], source=source, started=started,
                       original=messages, summary_tokens=summary_tokens)
        except (OSError, ValueError, RuntimeError) as exc:
            self.log.append("compact_archive_failed", worker_id=worker.id, error=type(exc).__name__)
            return
        messages[:] = planned

    def _compact_summary(
        self, worker: WorkerInstance, dropped: list[dict], digest: str, rnd: int, *, prefix: list[dict] | None = None
    ) -> tuple[str, str, int]:
        """返回 (摘要, 来源, 消耗 tokens)。默认用模型总结，失败退回确定性摘要。"""
        stop_event = self._stop_events.setdefault(worker.id, threading.Event())
        if stop_event.is_set():
            return digest, "digest", 0
        mode, value = self._compression_decision(worker, dropped)
        if mode == "summary":
            return value[:2000], "provider", 0
        if self.compact_summarizer is not None:
            try:
                text = str(self.compact_summarizer(dropped) or "").strip()
                if text:
                    return text[:2000], "llm", 0
            except Exception:                            # noqa: BLE001
                pass
        if mode == "digest" or stop_event.is_set():
            return digest, "digest", 0

        # Keep the ordinary request prefix intact so the provider can reuse it.
        # Tools are advertised for prefix identity only; this stream never executes them.
        prompt = [*(prefix if prefix is not None else dropped), {
            "role": "user",
            "content": value,
        }]
        specs = self._request_tools(self.wf.workers[worker.template], worker)
        content: list[str] = []
        counters: dict = {}
        started = time.perf_counter()
        try:
            for chunk in self._model_stream(worker, prompt, specs, stop_event):
                counters.update(chunk.get("usage") or {})
                self._beat(worker.id)
                if stop_event.is_set():
                    content.clear()
                    break
                choices = chunk.get("choices") or []
                if choices:
                    delta = choices[0].get("delta") or {}
                    if delta.get("content"):
                        content.append(delta["content"])
        except Exception as exc:                         # noqa: BLE001
            self.log.append("compact_summary_failed", worker_id=worker.id,
                            error=f"{type(exc).__name__}: {exc}")
            content.clear()

        usage = provider_usage(counters)
        tokens = usage["prompt"] + usage["completion"]
        if usage["receipt"] is not None:
            worker.generation_seconds += time.perf_counter() - started
            record_round_usage(self, worker, rnd, usage, purpose="compaction")
        text = "".join(content).strip()
        if not text:
            return digest, "digest", tokens
        return text[:2000], "llm", tokens

    @staticmethod
    def _digest(messages: list[dict]) -> str:
        """只取"说过什么、调过什么工具"，不保留原文——够唤醒记忆即可。"""
        parts: list[str] = []
        for item in messages:
            role = item.get("role")
            if role == "assistant":
                text = clip_text(_text_content(item.get("content")), 100, "历史回复")
                calls = [
                    str(call.get("function", {}).get("name", "?"))
                    for call in item.get("tool_calls") or []
                ]
                line = f"assistant: {text}".rstrip()
                if calls:
                    line += f" [工具 {', '.join(calls)}]"
                parts.append(line)
            elif role == "tool":
                parts.append(f"tool结果: {clip_text(_text_content(item.get('content')), 60, '工具结果')}")
            elif role == "user":
                parts.append(f"user: {clip_text(_text_content(item.get('content')), 80, '用户消息')}")
        return "\n".join(parts)[-1000:]
