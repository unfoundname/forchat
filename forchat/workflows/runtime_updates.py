"""Preserve the launch header and deliver later state as conversation messages."""
from __future__ import annotations

import hashlib
import json

from ..primitives.check_receipt import check_scope_cases
from ..text import clip_text
from ..tool_aliases import current_instructions
from .candidate_verification import verification_leaf
from .integration import integration_context
from .self_repair import coordinator_repair_notice, last_repair_report
from .workflow_gates import development_checks


def saved_context(runtime, worker):
    text_out = ""
    # 本 worker 自己的事实（落盘、长期保留；restart 会沿用同一份）
    facts = runtime.load_facts(runtime.facts_owner(worker))
    if facts:
        lines = []
        used = 0
        for name, content in facts.items():
            text = str(content)
            if len(text) > 1200:
                text = text[:1200] + "…"
            line = f"- {name}: {text}"
            if used + len(line) > 6000:
                lines.append("（其余记录已省略）")
                break
            lines.append(line)
            used += len(line)
        text_out += (
            "\n--- 已保存的事实 ---\n"
            + "\n".join(lines)
            + "\n"
        )

    # 本 worker 自己的 plan：私有，不进别人的提示词
    plan = runtime.load_plan(worker.id)
    if plan:
        compact = {
            "revision": plan.get("revision"),
            "goal": plan.get("goal"),
            "status": plan.get("status"),
            "steps": plan.get("steps"),
            "open_questions": plan.get("open_questions"),
        }
        text_out += (
            "\n--- 你的计划（私有，使用 record 更新）---\n"
            + json.dumps(compact, ensure_ascii=False)[:4000]
            + "\n"
        )
    return text_out


def _changed(worker, key, text):
    mark = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
    if worker.context_marks.get(key) == mark:
        return False
    worker.context_marks[key] = mark
    return True


def contract_context(runtime, worker, *, header="", initial=False):
    """Publish an initial contract or a changed version, never the entire history."""
    binding = worker.dispatch_preflight or {}
    relevant = {*binding.get("ancestor_contracts", ()), binding.get("shared_contract")}
    lines = []
    for key, item in dict(runtime.state.get("contracts") or {}).items():
        content = str(item.get("content") or "")
        if len(content) > 800 and key not in relevant:
            content = content[:800] + "…"
            if "read_contracts" in runtime.wf.workers[worker.template].tools:
                content += "（节选，用 contract 的 read 操作按 key 读取全文）"
        line = f"- {key} (v{item.get('version', 1)}, {item.get('status', 'draft')}): {content}"
        if (_changed(worker, "contract:" + key, line) or initial) and line not in header:
            lines.append(line)
    return "\n--- 冻结契约（跨模块接口，以最新版本为准）---\n" + "\n".join(lines) + "\n" if lines else ""


def append_updates(runtime, worker, messages):
    if not messages:
        return
    header = messages[0].get("content", "")
    changes = [contract_context(runtime, worker, header=header)]
    if development_checks(runtime.wf, runtime.wf.workers[worker.template]) and not verification_leaf(worker):
        root = runtime.workers.get(runtime._root_id)
        goals = check_scope_cases(root.dispatch_preflight or {}) if root else []
        names = json.dumps([case["name"] for case in goals], ensure_ascii=False)
        if goals and _changed(worker, "integration_goals", names):
            changes.append("交接待联调项时，integration_required 的键从这些主需求原名中选择 " + names
                           + "。本地 case_results 仍只填你被分配的验收项。")
    binding = worker.dispatch_preflight or {}
    previews = getattr(runtime, "previews", None)
    if previews and runtime.workspace:
        directory = binding.get("slice_checkout") or "."
        links = previews.active(runtime.workspace.root / directory)
        if links:
            urls = json.dumps(links, ensure_ascii=False)
            if _changed(worker, "previews", urls):
                changes.append("本轮宿主托管的真实预览入口：" + urls + "。请用 browser 自行核对页面。")
        elif worker.context_marks.pop("previews", None):
            changes.append("原托管预览已停止或候选版本已变化。请用本次启动回执中的新地址。")
    if text := "\n".join(filter(None, changes)):
        messages.append({"role": "user", "content": text})


def current_task(worker, header):
    parts = []
    if worker.task and (worker.delivery > 1 or worker.task not in str(header.get("content", ""))):
        parts.append("当前交付任务（优先于历史）：\n" + worker.task)
    if worker.last_instruction and worker.last_instruction != worker.task:
        parts.append("最新的父 Worker / 宿主澄清（原文）：\n" + worker.last_instruction)
    return "\n".join(parts)


def _binding_note(worker, previous):
    """A new delivery can change the authorized commands or review candidate."""
    prior = previous.get("dispatch_preflight") or {}
    binding = worker.dispatch_preflight or {}
    changes = {key: binding[key] for key in ("acceptance_cases", "acceptance_commit", "check_scope_baseline",
                                            "additional_outputs", "adopted", "review_candidate")
               if binding.get(key) is not None and binding[key] != prior.get(key)}
    if worker.check_scope and worker.check_scope != previous.get("check_scope"):
        changes["check_scope"] = worker.check_scope
    if worker.scope and worker.scope != previous.get("scope"):
        changes["scope"] = worker.scope
    if not changes:
        return ""
    return "本次交付的最新约束，以宿主校验为准：\n" + json.dumps(changes, ensure_ascii=False, separators=(",", ":"))


def append_resume_updates(worker, state):
    messages = state["messages"]
    header = messages[0].get("content", "")
    policy = header.partition("--- 宿主绑定信息")[0] if isinstance(header, str) else ""
    if policy != current_instructions(policy):
        note = {"role": "user", "content": "旧版终端入口已统一为 bash，后续命令仅使用 bash。"}
        if note not in messages:
            messages.append(note)
    if text := _binding_note(worker, state.get("execution") or {}):
        messages.append({"role": "user", "content": text})


def restore_work_updates(runtime, worker, row, view):
    """A durable claim can precede the next snapshot. A process cannot survive its executor."""
    binding = row["created"].get("dispatch_preflight") or {}
    if binding.get("board_batch") and binding.get("work_id") and not (worker.dispatch_preflight or {}).get("work_id"):
        worker.task = row["task"]
        worker.dispatch_preflight = {**(worker.dispatch_preflight or {}), **binding}
    for job in view.jobs.values():
        if job["state"] == "running" and job["workerId"] == worker.id and job["delivery"] == row["delivery"]:
            text = f"后台任务 {job['id']} 因执行器退出而中断，没有可用的完成回执。请核对现有文件后决定是否重试。"
            runtime._mailbox(worker.id).put({"sender":"后台任务","kind":"message","text":text})


def pending_context(runtime, worker):
    """A model summary is never the authority for check bindings or report status."""
    notes = []
    template = runtime.wf.workers[worker.template]
    if handoff := integration_context(runtime, worker):
        notes.append(handoff)
    if repair := coordinator_repair_notice(runtime, worker, template, last_repair_report(worker)):
        notes.append(repair)
    if (worker.check_scope and "run_checks" in template.tools
            and not development_checks(runtime.wf, template)):
        count = len(worker.check_scope.get("checks", []))
        notes.append(f"已冻结 {count} 项检查。如需复验，直接 run_checks({{}}) 沿用原范围。")
    if worker.report_draft.get("problem"):
        notes.append("本轮报告待补内容：" + clip_text(worker.report_draft["problem"], 900, "待补内容"))
    return "\n".join(notes)


def checkpoint_context(runtime, worker, header):
    """Re-pin the latest task and mutable host facts without replacing the prefix."""
    worker.context_marks.clear()
    notes = [current_task(worker, header), _binding_note(worker, {}), saved_context(runtime, worker)]
    notes.append(pending_context(runtime, worker))
    return "\n".join(note for note in notes if note)


def restart_messages(runtime, worker, messages):
    from ..primitives.context_ranges import exchanges, retain_numbers
    retain_numbers(worker.compression, list(exchanges(messages, worker.compression)), range(len(messages)))
    worker.compression.pop("transient", None)
    worker.compression.pop("prunable",None)
    worker.last_prompt_tokens = 0
    return [messages[0], {"role": "user", "content": checkpoint_context(runtime, worker, {})}]
