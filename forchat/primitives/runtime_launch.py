"""Durable launch inputs for Workers whose execution has not started."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from ..secrets_runtime import redact_secrets
from ..text import clip_text
from ..tool_aliases import concrete_tool_name, current_tool_name
from .worker_events import project_worker_events


def _context_path(directory: Path, worker_id: str) -> Path:
    return directory / "workers" / f"{worker_id}.launch.json"


def prepare_worker_launch(directory: Path, worker) -> dict:
    digest = None
    if worker.inherited_messages:
        data = json.dumps(worker.inherited_messages, ensure_ascii=False).encode("utf-8")
        target = _context_path(directory, worker.id)
        target.parent.mkdir(parents=True, exist_ok=True)
        # No reader can use this file until the subsequent worker_created event.
        with target.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        digest = sha256(data).hexdigest()
    return {"launch_context_sha256": digest, "facts_owner": worker.facts_owner,
            **({"worktree_ref": worker.worktree_ref} if worker.worktree_ref else {})}


def launch_evidence(events) -> tuple[set, set, set, set]:
    queued, admitted, forked, advanced = set(), set(), set(), set()
    for event in events:
        worker = event.get("worker_id")
        kind = event["type"]
        if kind == "worker_queued" and event.get("delivery", 1) == 1:
            queued.add(worker)
        elif kind in ("worker_launch_started", "worker_started", "worker_worktree", "workspace_worker",
                      "hook_action", "hook_spawn", "worker_force_stopped"):
            admitted.add(worker)
        elif kind == "worker_forked":
            forked.add(worker)
        elif kind == "round_start" and event.get("round", 0) > 1:
            advanced.add(worker)
    return queued, admitted, forked, advanced


def restore_dispatch_evidence(runtime, events, view):
    evidence = launch_evidence(events)
    admitted = evidence[1]
    runtime._dispatched_parents.update(
        row["parent"] for wid, row in view.workers.items()
        if row["parent"] and (wid in admitted or row["status"] == "queued")
    )
    return evidence


def repeatable_tools(runtime, template):
    if not template.one_per_parent or template.can_spawn or template.hooks:
        return set()
    return {name for name in template.tools if name in runtime.external and
            getattr(runtime.external[name][1], "repeatable_after_interruption", False) is True}


def recover_launch_context(runtime, worker, row, evidence) -> list[dict] | None:
    queued, admitted, forked, advanced = evidence
    if worker.delivery != 1:
        return None
    created = row["created"]
    if worker.parent_id is None:
        if (worker.id != runtime._root_id or worker.id in advanced
                or "launch_context_sha256" not in created):
            return None
    elif worker.id in admitted:
        # Pre-checkpoint versions could die during their first read-only tool call.
        # Only reissue work explicitly marked repeatable by the trusted tool binding.
        template = runtime.wf.workers[worker.template]
        safe = repeatable_tools(runtime, template)
        if not safe or worker.id in advanced or "launch_context_sha256" not in created:
            return None
        calls = {e.get("tool") for e in runtime.log.iter_events("tools")
                 if e.get("worker_id") == worker.id and e.get("type") == "tool_call"}
        if not calls.intersection(safe) or not calls.issubset(safe | {"update_worker_status", "rename"}):
            return None
    elif "launch_context_sha256" not in created:
        # Legacy history does not prove that a leaf was never sent to a process
        # or a remote lease. A shared coordinator can only have run in-thread.
        template = runtime.wf.workers.get(worker.template)
        if not (worker.id in queued and worker.id not in forked and runtime.shared_workspace
                and template is not None and template.can_spawn):
            return None
    digest = created.get("launch_context_sha256")
    if digest is None:
        return []
    try:
        data = _context_path(runtime.dir, worker.id).read_bytes()
        if not isinstance(digest, str) or sha256(data).hexdigest() != digest:
            return None
        messages = json.loads(data)
    except (OSError, ValueError):
        return None
    return messages if isinstance(messages, list) and all(isinstance(message, dict) for message in messages) else None


_RECORDED_EFFECT_TOOLS = {
    "write_file", "edit_file", "write_delivery_manifest", "write_artifact", "bash", "git",
    "write_plan", "write_note", "write_fact", "write_contract", "propose_contract_change",
    "decide_contract_change", "send_worker", "restart", "record", "contract", "send",
}


def dispatch_request_digest(args, template, task, scope, check_scope, baseline) -> str:
    inputs = {key: value for key, value in args.items() if key not in {"template", "task", "wait", "dedupe_key"}}
    data = json.dumps([template, task, sorted(scope), check_scope, baseline, inputs],
                      ensure_ascii=False, sort_keys=True).encode("utf-8")
    return sha256(data).hexdigest()


def _tool_key(name, args):
    if not isinstance(name, str) or not isinstance(args, dict):
        return None
    return name, json.dumps(args, sort_keys=True, ensure_ascii=False)


@dataclass
class FirstTurnRecovery:
    worker_id: str
    start_hooks: bool
    calls: dict = field(default_factory=dict)
    dispatches: dict = field(default_factory=dict)

    def claim_hooks(self) -> bool:
        run = self.start_hooks
        self.start_hooks = False
        return run

    def load_history(self, runtime, rows) -> None:
        self.dispatches = {
            key: (wid, rows[wid]["created"])
            for key, wid in runtime._spawn_keys.items() if runtime.workers[wid].parent_id == self.worker_id
        }
        pending = None
        for event in runtime.log.iter_events("tools"):
            if event.get("worker_id") != self.worker_id or event.get("delivery", 1) != 1:
                continue
            name = current_tool_name(event.get("tool"))
            if event["type"] == "tool_call":
                pending = _tool_key(name, event.get("arguments"))
                if pending is not None:
                    self.calls[pending] = None
            elif event["type"] == "tool_result" and pending is not None and pending[0] == name:
                self.calls[pending] = str(event.get("result") or "")
                pending = None

    def note(self) -> dict:
        lines = ["首轮执行在写入完整对话快照前中断。继续原任务，先核对日志里的动作及已派发 Worker。"]
        for worker, created in list(self.dispatches.values())[-20:]:
            lines.append(f"已派发 {worker} ({created['template']}) · {clip_text(created['task'], 240, '任务')}")
        for (tool, args), result in list(self.calls.items())[-12:]:
            action = clip_text(args, 200, "参数")
            outcome = "未记录结果" if result is None else clip_text(result, 350, "结果")
            lines.append(f"先前尝试 {tool} {action} · {outcome}")
        lines.append("未记录结果的操作可能已经生效。检查当前状态后再决定是否重试。")
        return {"role": "user", "content": redact_secrets("\n".join(lines))}

    def tool_result(self, call: dict) -> str | None:
        if concrete_tool_name(call["name"]) not in _RECORDED_EFFECT_TOOLS:
            return None
        try:
            key = _tool_key(call["name"], json.loads(call["arguments"] or "{}"))
        except ValueError:
            return None
        if key is None or key not in self.calls:
            return None
        result = self.calls[key]
        if result is None:
            return "该操作在中断前已尝试，结果未记入。请核对当前状态后再决定是否重试。"
        return "中断前的工具记录：\n" + result


def first_turn_recovery(runtime, worker) -> FirstTurnRecovery | None:
    recovery = runtime._first_turn_recovery
    return recovery if recovery is not None and recovery.worker_id == worker.id else None


def restore_launch_input(runtime, worker, row, snapshot, evidence) -> None:
    if snapshot.get("messages") or (context := recover_launch_context(runtime, worker, row, evidence)) is None:
        return
    worker.inherited_messages = context
    if worker.parent_id is None:
        runtime._first_turn_recovery = FirstTurnRecovery(worker.id, row["start_order"] < 0)
    else:
        runtime._unstarted_workers.add(worker.id)


def claim_unstarted_child(runtime, worker) -> bool:
    """Recheck cold launch data while the caller holds the run execution lease."""
    with runtime._lock:
        if worker.id not in runtime._unstarted_workers:
            return False
        events = runtime.log.read()
        row = project_worker_events(events).workers.get(worker.id)
        if (row is None or row["created"] is None or row["delivery"] != worker.delivery
                or row["status"] not in ("pending", "queued", "interrupted")):
            raise KeyError(f"{worker.id} 的原派发已开工、停止或无法核验")
        context = recover_launch_context(runtime, worker, row, launch_evidence(events))
        if context is None:
            raise KeyError(f"{worker.id} 的原派发已开工、停止或无法核验")
        worker.inherited_messages = context
        runtime._unstarted_workers.remove(worker.id)
        return True


def dispatch_owner(configured, cases, requested):
    if not configured or requested in configured or not isinstance(cases, list):
        return requested
    stages = {c["name"] for c in cases if isinstance(c, dict) and isinstance(c.get("name"), str)}
    matches = [owner for owner, required in configured.items() if required and set(required) <= stages]
    return matches[0] if len(matches) == 1 else requested


def requirement_id(parent, args):
    """A local key identifies one child of this Work, even across later deliveries."""
    key = args.get("dedupe_key")
    if not isinstance(key, str) or not 1 <= len(key.strip()) <= 80 or any(
            not (char.isalnum() or char in "-_") for char in key.strip()):
        raise ValueError("请为子需求填写 dedupe_key，使用 1–80 个文字、数字、连字符或下划线。")
    prefix = (parent.dispatch_preflight or {}).get("work_id", "root")
    return f"{prefix}/{key.strip()}"


def owner_key_problem(workflow, template, key):
    role = workflow.workers.get(template)
    if role and role.one_per_parent and role.owner_stages and key not in role.owner_stages:
        return f"模板 {template} 的派单须使用职责键 {next(iter(role.owner_stages))}。"
    owners = [name for name, role in workflow.workers.items() if key in role.owner_stages]
    if owners and template not in owners:
        return f"职责键 {key} 由 {' / '.join(owners)} 的签收计划使用；请为 {template} 指定独立的 dedupe_key。"
    return None


def restore_spawn_keys(runtime, events, rows):
    legacy = set()
    for wid, worker in runtime.workers.items():
        created = rows[wid]["created"]
        if worker.parent_id is None:
            continue
        if "dedupe_key" not in created:
            legacy.add(wid)
        elif (key := created.get("dedupe_key")) and not owner_key_problem(runtime.wf, worker.template, key):
            # The event retains the original assignment while this index tracks valid claims.
            runtime._spawn_keys[key] = wid
    if not legacy:
        return
    calls = {(e.get("worker_id"), e.get("tool"), e["ts"]): e.get("arguments", {})
             for e in runtime.log.iter_events("tools")
             if e.get("type") == "tool_call" and e.get("tool") in ("spawn", "spawn_batch", "dispatch")}
    pending = {}
    for event in events:
        wid, kind = event.get("worker_id"), event["type"]
        if kind == "tool_call" and event.get("tool") in ("spawn", "spawn_batch", "dispatch"):
            args = calls.get((wid, event["tool"], event["ts"]), {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            specs = [args] if event["tool"] == "spawn" else args.get("children", [])
            pending[wid] = [dict(spec) for spec in specs if isinstance(spec, dict)]
        elif kind == "worker_created":
            specs = pending.get(event.get("parent"), [])
            for index, spec in enumerate(specs):
                if (spec.get("template") == event.get("template")
                        and str(spec.get("task", "")).strip() == str(event.get("task", "")).strip()):
                    if wid in legacy:
                        key = spec.get("dedupe_key") or f"{event['template']}\n{event['task'].strip()}"
                        if not owner_key_problem(runtime.wf, event["template"], str(key)):
                            runtime._spawn_keys[str(key)] = wid
                        legacy.discard(wid)
                    specs.pop(index)
                    break
        elif kind in ("tool_result", "tool_error", "tool_denied", "tool_rejected", "worker_done"):
            pending.pop(wid, None)
    for wid in legacy:
        created = rows[wid]["created"]
        runtime._spawn_keys[f"{created['template']}\n{created['task'].strip()}"] = wid
