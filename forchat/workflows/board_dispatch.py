"""Publish a set of independent outcomes. Only the claimant chooses which one to take."""

from __future__ import annotations

import json
from collections import Counter
from hashlib import sha256

from ..primitives.runtime_launch import requirement_id
from ..primitives.schema import text
from ..primitives.task_board import change
from ..primitives.workspace import worker_root
from ..tool_output import ToolOutput
from .candidate_verification import verification_run
from .claim_fit import slot_model
from .claiming import card_fit, conflicts, needs_claim
from .delivery.release_notes import redundant_assignment
from .dispatch_acceptance import prepare_cases
from .workflow_gates import deferred_acceptance


def _strings(item, name):
    values = item.get(name, [])
    if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
        raise ValueError(f"{name} 须为非空字符串组成的数组")
    return list(dict.fromkeys(v.strip() for v in values))


def _schedule(runtime, worker, template, children, plan, args):
    from .dispatch_plan import resolve_assignment

    if (
        not deferred_acceptance(runtime.wf)
        or "board" not in template.tools
        or verification_run(worker)
        or args.get("mode") == "verify"
        or (plan or {}).get("verify_existing")
        or not runtime.shared_workspace
        or not runtime.worktree_factory
    ):
        raise ValueError("共享认领需要已启用任务板和 Git 工作树的开发任务。")
    if not all(isinstance(c, dict) for c in children):
        raise ValueError("任务板每个子项都需要描述和目标。")
    pool = args.get("pool", [{k: c[k] for k in ("template", "model") if k in c} for c in children])
    if not isinstance(pool, list) or not pool:
        raise ValueError("pool 需要列出本批可用的 Worker 模板。")
    if len(pool) > runtime.max_total_workers:
        raise ValueError("pool 超过了本次可用的 Worker 上限。")
    pool = [{"template": v} if isinstance(v, str) else v for v in pool]
    for seat in pool:
        if (
            not isinstance(seat, dict)
            or set(seat) - {"template", "model"}
            or seat.get("template") not in template.can_spawn
        ):
            raise ValueError("pool 中只能填写可派生的实现模板及可选 model。")
        tpl = runtime.wf.workers[seat["template"]]
        if (
            tpl.dispatch_acceptance != "requirement"
            or not tpl.implementation_worktree
            or "board" not in tpl.tools
            or tpl.shared_check_script
        ):
            raise ValueError(f"{tpl.name} 不可用作任务板实现者，独验须单独派发。")
        routes = getattr(runtime, "worker_models", None)
        if "model" in seat and (
            not routes or not isinstance(seat["model"], str) or seat["model"] not in routes.routes
        ):
            raise ValueError("pool 中的 model 不在本轮可选模型中。")
        if "board" not in {x["function"]["name"] for x in runtime._tool_specs(tpl)}:
            raise ValueError(f"{tpl.name} 无权认领任务。")
    cards = {}
    root = worker_root(worker, runtime.workspace)
    for entry in children:
        if (
            entry.get("template") not in template.can_spawn
            or not runtime.wf.workers[entry["template"]].implementation_worktree
        ):
            raise ValueError("独验不能与任务板中的开发目标混派。")
        unsupported = set(entry) - {
            "task",
            "template",
            "model",
            "dedupe_key",
            "acceptance_cases",
            "after",
            "write_scopes",
        }
        if unsupported:
            raise ValueError("共享任务板不接受定向交接字段 " + ", ".join(sorted(unsupported)))
        task = text(entry.get("task"), "任务描述")
        if reason := redundant_assignment(runtime, worker, runtime.wf.workers[entry["template"]], task):
            raise ValueError(reason)
        key = requirement_id(worker, entry)
        if key in cards:
            raise ValueError(f"任务 {key} 重复，请合成同一项或给不同目标独立的 dedupe_key。")
        resolved = resolve_assignment(entry, worker, plan, deferred=True)
        targets = prepare_cases(resolved, "milestones", worker, None, root, runtime.guard, worker.scope)
        prefix = key.rpartition("/")[0]
        after = [v if "/" in v else prefix + "/" + v for v in _strings(entry, "after")]
        scopes = [v.replace("\\", "/").rstrip("/") for v in _strings(entry, "write_scopes")]
        cards[key] = {"id": key, "task": task, "after": after, "write_scopes": scopes, **targets}
    available = {key for key, c in list(runtime._board.cards.items()) if c["parent"] == worker.id}
    waiting = set(cards)
    while waiting:
        ready = {key for key in waiting if set(cards[key]["after"]) <= available}
        if not ready:
            raise ValueError("after 包含循环依赖或未发布的任务，未创建本批 Worker。")
        waiting -= ready
        available.update(ready)
    return list(cards.values()), pool


def use_board(runtime, worker, template, args, children):
    if "pool" in args:
        return True
    if (
        "board" not in template.tools
        or verification_run(worker)
        or args.get("mode") == "verify"
        or not all(
            isinstance(c, dict)
            and c.get("template") in template.can_spawn
            and runtime.wf.workers[c["template"]].implementation_worktree
            and not c.get("recheck_of")
            for c in children
        )
    ):
        return False
    return (
        args.get("mode") == "develop"
        or (worker.dispatch_preflight or {}).get("board_batch")
        or any("after" in c or "write_scopes" in c for c in children)
        or any(post["worker_id"] == worker.id for post in list(runtime._board.batches.values()))
    )


def operation(runtime, worker, tpl, args, children, plan, brief, checkpoint, public):
    cards, pool = _schedule(runtime, worker, tpl, children, plan, args)
    payload = {"parent": worker.id, "cards": cards, "pool": pool, "brief": brief, "checkpoint": checkpoint}
    batch = "board-" + sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    board = runtime._board
    with runtime._lock:
        if batch in board.batches:
            return _receipt(runtime, worker, batch, [], [], reused=True)
        for card in cards:
            key = card["id"]
            if key in board.cards or "owner:" + key in runtime._spawn_keys:
                raise ValueError(f"{key} 已在本层，原目标不变。board 查看负责人，返修用 send，仅发布新项。")
        if checkpoint and any(card["after"] for card in cards):
            raise ValueError("已选中间提交时请只发可从该版本开工的项。")
        if brief:
            from .dispatch_plan import publish_shared

            if problem := publish_shared(runtime, worker, brief):
                raise ValueError(problem.removeprefix("错误："))
        change(
            runtime,
            "board_published",
            worker_id=worker.id,
            delivery=worker.delivery,
            batch=batch,
            parent_plan=plan,
            **payload,
        )
    started, errors = fill(runtime, worker, tpl, batch)
    result = _receipt(runtime, worker, batch, started, errors)
    if args.get("wait") and started:
        from .model_tools import wait_args

        request = {"worker_ids": started}
        if public:
            request = wait_args(runtime, worker, tpl, request)
        return ToolOutput(str(result) + "\n" + runtime._tool_wait_workers(worker, tpl, request), result.value)
    return result


def _receipt(runtime, worker, batch, started, errors, *, reused=False):
    with runtime._lock:
        board = runtime._board
        rows = board.rows(runtime.workers, batch=batch)
        clashes = [
            f"{r['workId']} 的{p}"
            for r in rows
            for p in conflicts(runtime, board.cards[r["workId"]], earlier_only=True)
        ]
        members = [
            w.id for w in runtime.workers.values() if (w.dispatch_preflight or {}).get("board_batch") == batch
        ]
    lines = [
        f"dispatch 已提交 {len(started)} 个: {', '.join(started)}",
        f"共享板 {batch} "
        + ("已存在，沿用原批次。" if reused else "已发布。")
        + "实现者自己认领，不能按序号推测负责人。board 查看归属，wait 收取结果。",
    ]
    if clashes:
        lines.append("共享路径提醒，请核对契约是否已明确唯一写入者：" + "；".join(clashes[:6]))
    if reused:
        lines.append("沿用原实例：" + ", ".join(members))
    if targets := (worker.dispatch_preflight or {}).get("acceptance_cases"):
        lines.append("沿用验收目标：" + "、".join(t["name"] for t in targets))
    if errors:
        lines.append("失败：" + "；".join(errors[:3]))
    return ToolOutput(
        "\n".join(lines),
        {
            "batch": batch,
            "workers": members,
            "started": started,
            "tasks": rows,
            "errors": errors,
            "conflicts": clashes,
        },
    )


def _invitations(runtime, post, ready, active, occupied, vacancies):
    """When seats are scarce, invite matching abilities first, never bind the work."""
    slots = [(i, slot) for i, slot in enumerate(post["pool"]) if i not in occupied]
    if min(vacancies, runtime.max_workers - runtime._active_worker_count()) >= len(slots):
        return slots
    fits = (card_fit(runtime, c) for c in ready)
    demand = Counter((fit.template, fit.model) for fit in fits if fit.template)

    def consume(name, model):
        for key in ((name, model), (name, "")):
            if demand[key] > 0:
                demand[key] -= 1
                return True
        return False

    for member in active:
        if needs_claim(member):
            consume(member.template, member.dispatch_preflight.get("model_choice"))
    preferred: list[tuple[int, dict]] = []
    others: list[tuple[int, dict]] = []
    for i, slot in slots:
        match = consume(slot["template"], slot_model(runtime, slot))
        (preferred if match else others).append((i, slot))
    return preferred + others


def fill(runtime, worker, tpl, batch=None):
    """Start unassigned Workers only when actual, claimable outcomes outnumber open seats."""
    board = runtime._board
    started, errors = [], []
    with runtime._lock:
        batches = [
            item
            for key, item in board.batches.items()
            if item["worker_id"] == worker.id and (not batch or batch == key)
        ]
    for post in batches:
        key = post["batch"]
        with runtime._lock:
            ready = [
                board.cards[c["id"]]
                for c in post["cards"]
                if board.ready(board.cards[c["id"]], runtime.workers)
            ]
            if not ready:
                continue
            members = [
                w for w in runtime.workers.values() if (w.dispatch_preflight or {}).get("board_batch") == key
            ]
            active = [
                w for w in members if w.status in ("running", "queued", "pending") or w.id in runtime._followups
            ]
            # An interrupted claimant still owns its turn. Never create a chain of duplicate
            # Workers when the model or a service failed before its first claim.
            stranded = [w for w in members if needs_claim(w) and w not in active]
            if stranded:
                errors.append("认领前中断，请恢复原实例：" + "、".join(w.id for w in stranded))
            vacancies = len(ready) - sum(map(needs_claim, active)) - len(stranded)
            occupied = {w.dispatch_preflight["board_slot"] for w in active + stranded}
            invitations = _invitations(runtime, post, ready, active, occupied, vacancies)
        for i, slot in invitations:
            if vacancies <= 0:
                break
            with runtime._lock:
                if runtime._active_worker_count() >= runtime.max_workers:
                    break
            attempt = f"{i + 1}-{len(members) + 1}"
            assignment = {
                **slot,
                "task": "在共享任务板选择并认领一项就绪需求。",
                "dedupe_key": f"{key}-{attempt}",
            }
            result, wid = runtime._spawn_child(
                worker,
                tpl,
                assignment,
                parent_plan=post["parent_plan"],
                brief=post["brief"],
                checkpoint=post["checkpoint"],
                seat={"board_batch": key, "board_slot": i},
            )
            if wid:
                vacancies -= 1
                started.append(wid)
            else:
                errors.append(result)
    return started, errors
