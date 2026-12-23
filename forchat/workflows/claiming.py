"""Worker claim strategy and workflow-specific ranking on the shared board."""
from __future__ import annotations

import json
import re
import time
from collections import Counter

from ..primitives.task_board import change
from ..tool_output import ToolOutput
from .claim_fit import ClaimFit, comparable_history


def needs_claim(worker):
    binding = worker.dispatch_preflight or {}
    return bool(binding.get("board_batch") and not binding.get("work_id"))


# A hint only. No role names, product concepts or instance IDs are assigned here.
CLAIM_WINDOW = 5.0


def _terms(value):
    words = re.findall(r"[a-z][a-z0-9]{1,}|[\u3400-\u9fff]+", value.casefold())
    for word in words:
        if word.isascii():
            yield word
        else:
            for index in range(len(word) - 1):
                yield word[index : index + 2]


def capability_fit(card, templates, *, adjustments=None):
    """Suggest a template only when the pool has a distinct matching capability."""
    candidates = {tpl.name: tpl for tpl in templates}
    if len(candidates) < 2:
        return ""
    key = set(_terms(card["id"].rsplit("/", 1)[-1]))
    # The opening describes the deliverable. The rest often describes the
    # system it exercises. The latter cannot suggest a role on its own.
    title = re.split(r"[：:。!?！？\n]", card["task"], maxsplit=1)[0][:120]
    intent = key | set(_terms(title))
    details = set(_terms(" ".join([card["task"][:320], *(c["name"] for c in card["acceptance_cases"])])))
    profiles = {
        name: set(_terms(" ".join([name, tpl.description, *tpl.skills]))) for name, tpl in candidates.items()
    }
    counts = Counter(term for profile in profiles.values() for term in profile)
    scores = {}
    for name, profile in profiles.items():
        exclusive = {term for term in profile if counts[term] == 1}
        role = name.casefold()
        explicit = role in key or (re.fullmatch("[a-z]{3,}", role) and role + "s" in key)
        primary = len(exclusive & intent)
        support = int(bool(exclusive & (details - intent))) if primary else 0
        scores[name] = primary + support + (4 if explicit else 0)
    # Prior success in a different specialty cannot create topical relevance.
    # Shared capabilities are valid evidence of relevance when breaking a tie.
    adjusted = dict(scores)
    if adjustments:
        for name, delta in adjustments.items():
            if scores[name] or len(profiles[name] & intent) >= 2:
                adjusted[name] += delta
    first, second = sorted(scores, key=adjusted.__getitem__, reverse=True)[:2]
    margin = adjusted[first] - adjusted[second]
    lead = scores[first] - max(score for name, score in scores.items() if name != first)
    if scores[first] >= 3 and (margin >= 2 or (lead >= 2 and margin >= 1)):
        return first
    # A weak prior must not create a specialization out of a single word.
    if margin >= 1 and adjusted[first] > scores[first] and len(profiles[first] & intent) >= 2:
        return first
    return ""


def card_fit(runtime, card):
    post = runtime._board.batches[card["batch"]]
    pool = post.get("pool", ())
    templates = [runtime.wf.workers[s["template"]] for s in pool]
    scores, models, evidence = comparable_history(runtime, card, pool)
    name = capability_fit(card, templates, adjustments=scores)
    if not name and len(scores) == 1 and models:
        name = next(iter(models))
    return ClaimFit(name, models.get(name, ""), evidence)


def _contenders(runtime, worker, batch, fit):
    if not fit.template or fit.matches(worker) or runtime.scheduler.max_concurrent <= 1:
        return []
    return [
        peer
        for peer in runtime.workers.values()
        if fit.matches(peer)
        and peer.status == "running"
        and needs_claim(peer)
        and peer.dispatch_preflight["board_batch"] == batch
        and peer.id not in runtime._waiting_claims
        and not runtime._worker_interrupt_reason(peer)
    ]


def _short(row, limit=165):
    task = row["title"]
    return {
        "id": row["workId"],
        "state": row["state"],
        "owner": row["owner"],
        "revision": row["revision"],
        "task": task[:limit] + ("…" if len(task) > limit else ""),
        "goals": row["targets"],
        "after": row["after"],
        "write_scopes": row["writeScopes"],
    }


def listing(runtime, worker, *, initial=False):
    board = runtime._board
    batch = (worker.dispatch_preflight or {}).get("board_batch")
    with runtime._lock:
        if initial:
            rows = board.rows(runtime.workers, batch=batch)
        else:
            rows = board.rows(runtime.workers)
        compact = [_short(row, 230 if initial else 800) for row in rows]
        if initial:
            for info in compact:
                if info["state"] != "ready":
                    continue
                fit = card_fit(runtime, board.cards[info["id"]])
                if fit.template:
                    info["fit"] = fit.template
                if fit.model:
                    info["fit_model"] = fit.model
    text = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    return text, rows


def invitation(runtime, worker):
    if not needs_claim(worker):
        return ""
    return (
        "当前还未认领。按你的能力从本批 ready 项中自行选择，第一步只调用 board，"
        '参数 {"action":"claim","choices":["首选ID","备选ID"]}。fit 是能力提示。优先选自己擅长的，通用实现者优先补空缺。按偏好列出所有能做的备选，'
        "每人只取得一项，不能代别人认领。拿到正式目标再实现。\n" + listing(runtime, worker, initial=True)[0]
    )


def conflicts(runtime, selected, *, earlier_only=False):
    result = []
    for card in runtime._board.cards.values():
        if earlier_only and card == selected:
            break
        if card["parent"] != selected["parent"] or card == selected:
            continue
        for a in selected["write_scopes"]:
            for b in card["write_scopes"]:
                left, right = a.casefold() + "/", b.casefold() + "/"
                if left.startswith(right) or right.startswith(left):
                    result.append(f"{a} 与 {card['id']} 的 {b}")
    return result


def board_action(runtime, worker, tpl, args):
    action = args.get("action", "list")
    if action == "list":
        text, rows = listing(runtime, worker)
        return ToolOutput(text or "[]", {"tasks": rows})
    if action != "claim":
        return "错误：board.action 可选 list 或 claim。通过 report 交付，返修沿用 send。"
    binding = worker.dispatch_preflight or {}
    batch = binding.get("board_batch")
    if not batch or not worker.parent_id or not tpl.implementation_worktree:
        return "错误：只有在本批等待认领的实现 Worker 可以认领，不能代其他人操作。"
    choices = args.get("choices")
    if (
        not isinstance(choices, list)
        or not choices
        or not all(isinstance(k, str) and k.strip() for k in choices)
    ):
        return "错误：choices 需要一个或多个任务 ID，按你自己的偏好排列。"
    version = args.get("revision")
    board = runtime._board
    mailbox = runtime._mailbox(worker.id)
    started = time.monotonic()
    yielded: set[str] = set()
    with runtime._lock:
        offered = {v["id"]: v for v in board.cards.values() if v["batch"] == batch}
        offered.update({v["id"].split("/")[-1]: v for v in list(offered.values())})
    try:
        while True:
            with runtime._lock:
                cursor = mailbox.cursor()
                binding = worker.dispatch_preflight or {}
                if current := binding.get("work_id"):
                    return ToolOutput(
                        f"你已认领 {current}，本轮继续原目标。", {"work_id": current, "owner": worker.id}
                    )
                if runtime._worker_interrupt_reason(worker) or worker.status not in (
                    "pending",
                    "queued",
                    "running",
                ):
                    return "错误：当前 Worker 已停止。"
                # Re-select after every wake, within this claimant's actual preferences only.
                selected = next(
                    (
                        (index, offered[key.strip()])
                        for index, key in enumerate(choices, 1)
                        if key.strip() in offered and board.ready(offered[key.strip()], runtime.workers)
                    ),
                    None,
                )
                if not selected:
                    return ToolOutput(
                        "所选项已被认领、尚未就绪或不在本批。请从本批 ready 项重新选择。\n"
                        + listing(runtime, worker, initial=True)[0],
                        {"claimed": False},
                    )
                rank, card = selected
                if version is not None and (type(version) is not int or version != card["revision"]):
                    return "错误：任务版本已变化，请用 board 查看后重新认领。"
                fit = card_fit(runtime, card)
                remaining, _ = runtime._wait_time_remaining(worker, started + CLAIM_WINDOW)
                peers = _contenders(runtime, worker, batch, fit) if remaining > 0 else []
                if not peers:
                    return _accept(runtime, worker, card, choices, rank, fit, yielded, started)
                # Only running peers can hold a preference window. Two claimants
                # never wait on one another, and the deadline never restarts.
                runtime._waiting_claims[worker.id] = batch
                for peer in peers:
                    yielded.add(peer.id)
                    if future := runtime._futures.get(peer.id):
                        mailbox.watch(future)
            mailbox.wait(cursor, remaining)
    finally:
        with runtime._lock:
            runtime._waiting_claims.pop(worker.id, None)
            for peer, other_batch in runtime._waiting_claims.items():
                if batch == other_batch:
                    runtime._mailbox(peer).wake()


def _accept(runtime, worker, selected, choices, rank, fit, yielded, started):
    binding = worker.dispatch_preflight
    batch = binding["board_batch"]
    key = selected["id"]
    if "owner:" + key in runtime._spawn_keys:
        return "错误：该需求已有当前负责人，不能重复认领。"
    revision = selected["revision"] + 1
    claim = {
        "work_id": key,
        "acceptance_cases": selected["acceptance_cases"],
        "write_scopes": selected["write_scopes"],
        "board_revision": revision,
    }
    clashes = conflicts(runtime, selected)
    change(
        runtime,
        "task_claimed",
        worker_id=worker.id,
        delivery=worker.delivery,
        parent=worker.parent_id,
        batch=batch,
        work_id=key,
        revision=revision,
        choices=choices,
        task=selected["task"],
        binding=claim,
        conflicts=clashes,
        fit=fit.template,
        **({"fit_model": fit.model} if fit.model else {}),
        **({"fit_history": fit.history} if fit.history else {}),
        preference=rank,
        yielded_to=sorted(yielded),
        wait_ms=round((time.monotonic() - started) * 1000),
    )
    worker.dispatch_preflight = {**binding, **claim}
    worker.task = selected["task"]
    runtime._spawn_keys["owner:" + key] = worker.id
    runtime._mailbox(worker.parent_id).wake()
    warning = "\n共享路径提醒，请先协调写入范围：" + "；".join(clashes[:8]) if clashes else ""
    data = {**claim, "task": worker.task, "owner": worker.id, "claimed": True}
    return ToolOutput(
        "已认领，本次唯一任务和冻结目标如下。\n"
        + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        + warning,
        data,
    )
