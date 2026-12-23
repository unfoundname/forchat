"""Expose committed inputs to the dispatcher without signing or advancing its tree."""
from __future__ import annotations

import json
import re
import time
from subprocess import SubprocessError

from .delivery.delivery_records import integration_steps
from .dispatch_paths import registered_slice
from .workflow_gates import can_dispatch_commit, deferred_acceptance, development_checks


def _source_tree(runtime, parent, child):
    binding = child.dispatch_preflight or {}
    directory = binding.get("slice_checkout")
    origin = (parent.dispatch_preflight or {}).get("slice_checkout") or "."
    if (child.parent_id != parent.id or not development_checks(runtime.wf, runtime.wf.workers[child.template])
            or not directory or child.scope != [directory] or binding.get("origin_checkout") != origin):
        raise ValueError("中间提交只能来自自己直接派发的实现工作树")
    factory = runtime.worktree_factory
    tree = registered_slice(factory, runtime.workspace.root, directory)
    container = factory.target_root if origin == "." else runtime.workspace.root / origin / ".worktrees"
    if tree.parent != container or tree.resolve(strict=True) != tree:
        raise ValueError("来源工作树不在原派发目录")
    return tree


def checkpoint_for_batch(runtime, parent, template, children, args):
    """A model-supplied ref alone is never a worktree capability."""
    if "from_commit" not in args:
        return None
    ref = args["from_commit"]
    if (can_dispatch_commit(template) and deferred_acceptance(runtime.wf)
            and isinstance(ref, str) and re.fullmatch("[a-f0-9]{7,64}", ref)):
        # A unique ID for this owner's current HEAD is an ordinary dispatch.
        # A different tree or an older revision still needs an announced checkpoint.
        binding = parent.dispatch_preflight or {}
        checkout = binding.get("slice_checkout")
        factory = runtime.worktree_factory
        try:
            if checkout and parent.scope == [checkout] and factory is not None:
                tree = registered_slice(factory, runtime.workspace.root, checkout)
                head, branch = factory.position(tree)
                if (branch == binding.get("slice_branch") and head.startswith(ref)
                        and (head == ref or factory.revision(tree, ref) == head)):
                    return None
            elif not checkout and factory is not None:
                merges = integration_steps(runtime, parent)
                head = merges[-1]["target"] if merges else binding.get("integration_base")
                root = runtime.workspace.root
                current = factory.revision(root)
                if not head and parent.id == runtime._root_id and not parent.scope and not parent.parent_id:
                    # Before first dispatch the verified checkout is the only origin.
                    # No scope or historical checkout is acquired by spelling its HEAD.
                    head = current
                if (head and head.startswith(ref) and current == head
                        and (head == ref or factory.revision(root, ref) == head)):
                    return None
        except (OSError, RuntimeError, SubprocessError) as exc:
            raise ValueError(f"无法核对当前提交：{exc}") from exc
    if (not can_dispatch_commit(template) or not deferred_acceptance(runtime.wf)
            or not isinstance(ref, str) or not re.fullmatch(r"[a-f0-9]{7,64}", ref)
            or not all(isinstance(c, dict) and c.get("template") in template.can_spawn
                       and runtime.wf.workers[c["template"]].implementation_worktree for c in children)):
        raise ValueError("from_commit 只接受 wait 通知的中间提交，限实现任务")
    matches = [row for row in runtime.log.query(type="slice_checkpoint", worker_id=parent.id)
               if row["delivery"] == parent.delivery and row["head"].startswith(ref)]
    if len({row["head"] for row in matches}) != 1:
        raise ValueError("请使用本轮 wait 通知的唯一 from_commit，常规派工省略它")
    checkpoint = matches[-1]
    owner = runtime.workers.get(checkpoint["owner"])
    if not owner or owner.delivery != checkpoint["owner_delivery"] or owner.status not in ("running", "done"):
        raise ValueError("中间提交的原负责人已中断或换轮，请等待新的提交")
    try:
        tree = _source_tree(runtime, parent, owner)
        binding = owner.dispatch_preflight
        factory = runtime.worktree_factory
        tip, branch = factory.position(tree)
        if (branch != binding["slice_branch"] or branch != checkpoint["branch"]
                or binding["slice_checkout"] != checkpoint["checkout"] or binding["slice_base"] != checkpoint["base"]
                or not factory.contains(checkpoint["head"], tip, tree)):
            raise ValueError("原分支或版本已改变")
    except (OSError, ValueError, RuntimeError, SubprocessError) as exc:
        raise ValueError(f"无法核对 from_commit：{exc}") from exc
    return checkpoint


class CommitWatch:
    """Check for changes inside an existing wait. Never poll Git once per heartbeat."""

    def __init__(self, runtime, parent):
        self.runtime = runtime
        self.parent = parent
        self.hints = {}
        self.next_check = 0.0
        self.seen = {(e["owner"], e["head"]) for e in
                     runtime.log.query(type="slice_checkpoint", worker_id=parent.id)}

    def observe(self, pending):
        if time.monotonic() < self.next_check:
            return ""
        self.next_check = time.monotonic() + 0.5
        notes = []
        for wid in pending:
            owner = self.runtime.workers.get(wid)
            if not owner or owner.status != "running" or owner.report:
                continue
            try:
                if note := self._changed(owner):
                    notes.append(note)
            except (OSError, ValueError, RuntimeError, SubprocessError):
                # A disappearing checkout or a transient ref lock is not a delivery.
                self.hints.pop(wid, None)
        return "\n".join(notes)

    def _changed(self, owner):
        runtime, parent = self.runtime, self.parent
        factory = runtime.worktree_factory
        binding = owner.dispatch_preflight or {}
        branch = binding.get("slice_branch")
        if not branch or not factory or not binding.get("work_id"):
            return ""
        hint = factory.ref_change_hint(branch)
        if self.hints.get(owner.id) == hint:
            return ""
        self.hints[owner.id] = hint
        tree = _source_tree(runtime, parent, owner)
        head, current_branch = factory.position(tree)
        base = binding["slice_base"]
        if branch != current_branch or head == base or (owner.id, head) in self.seen:
            return ""
        if not factory.contains(base, head, tree):
            return ""
        # A follow-up often begins by merging its parent's current revision.
        # Only advertise additions relative to their current common ancestor.
        target = runtime.workspace.root / binding["origin_checkout"]
        paths = sorted(factory.commit_paths(target, head, base="HEAD", since_fork=True) - {""})
        if not paths:
            return ""
        with runtime._lock:
            if owner.status != "running" or owner.report or runtime._worker_interrupt_reason(parent):
                return ""
            runtime.log.append("slice_checkpoint", worker_id=parent.id, delivery=parent.delivery,
                               owner=owner.id, owner_delivery=owner.delivery, head=head, base=base,
                               checkout=binding["slice_checkout"], branch=branch, paths=paths[:24])
        self.seen.add((owner.id, head))
        return (f"{owner.id} 已有中间提交 {head}，仍在开发。分支新增或修改 {len(paths)} 个文件，"
                f"包括 {json.dumps(paths[:12], ensure_ascii=False)[:850]}。"
                f"依赖此版本的需求现在调用 dispatch，批次顶层填 from_commit=\"{head}\"。"
                "其他就绪项按契约直接派发。此通知不代表验收或合并。")
