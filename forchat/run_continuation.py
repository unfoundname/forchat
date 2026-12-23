"""Reclaim a project's last verified model interruption, without creating a second run."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from tempfile import mkdtemp

from .api_balance import require_balance
from .input_snapshot import tree_manifest, tree_sha256
from .primitives.store import EventLog
from .primitives.worker_events import model_interruption, project_worker_events
from .project_input import input_filter
from .project_retry import read_attempt
from .project_state import write_project_state
from .project_versions import MAINTENANCE_RUN
from .project_working_directory import claim_project_directory, read_workspace_binding
from .run_history import root_delivery_outcome
from .workflows.dispatch_paths import registered_slice
from .workflows.workflow_gates import uses_implementation_worktrees

_CHECKPOINTS = {"balance_required": ("balanceCheckpoint", "balance_checkpoint"),
                "network_interrupted": ("networkCheckpoint", "network_checkpoint")}


def resume_parameters(payload):
    common = {"text", "additional_tokens", "wall_seconds", "until_complete", "round_limits"}
    if not isinstance(payload, dict):
        raise ValueError("invalid resume options")
    if "expectedState" not in payload:
        if payload.keys() - common:
            raise ValueError("invalid resume options")
        return payload
    expected = payload["expectedState"]
    if isinstance(expected, str) and expected in _CHECKPOINTS:
        field, key = _CHECKPOINTS[expected]
        if set(payload) != {"expectedState", field}:
            raise ValueError("请提供本次模型中断的检查点")
        stamp = payload[field]
        if type(stamp) not in (float, int) or not 0 < stamp <= 10**12 or not isfinite(stamp):
            raise ValueError("无效的模型中断时间。")
        return {key: stamp}
    if expected not in ("interrupted", "paused") or len(payload) != 1:
        raise ValueError("请按暂停或中断状态恢复原运行")
    return {"interrupted_only" if expected == "interrupted" else "active_only": True}


def resource_options(events, definition, live):
    limits = next((e for e in reversed(events) if e.get("type") == "run_resource_limits"), {})
    historical = any(e.get("type") in ("worker_worktree", "worker_worktree_failed") for e in events)
    declared = uses_implementation_worktrees(definition)
    enabled = limits.get("worktrees", historical or declared)
    options = {k: limits.get(k) for k in ("memory_mb", "run_memory_mb", "run_cpu_seconds", "run_disk_mb")}
    return dict(
        options,
        worktrees=enabled,
        template_history=limits.get("template_history", {}),
        claim_history=limits.get("claim_history", {}),
        model_snapshot=limits.get("worker_models"),
        service_snapshot=limits.get("service_providers"),
        seeded_worktrees=limits.get("seeded_worktrees", enabled and declared and live is None),
    )


@dataclass
class ModelCheckpoint:
    source: Path
    at: float
    owners: tuple
    kind: str

    def restore(self, runtime, events):
        view = project_worker_events(events)
        if root_delivery_outcome(view).get(_CHECKPOINTS[self.kind][0]) != self.at:
            raise ValueError("中断记录已变化，未恢复。")
        for wid in self.owners:
            worker = runtime.workers[wid]
            if not runtime.has_resume_inputs(worker) or worker.status == "killed":
                raise ValueError(f"{wid} 的执行快照不可用。")
            assignment = worker.dispatch_preflight or {}
            if checkout := assignment.get("slice_checkout"):
                factory = runtime.worktree_factory
                if not factory or worker.scope != [checkout]:
                    raise ValueError("原工作树权限已变化。")
                directory = registered_slice(factory, self.source, checkout)
                head, branch = factory.position(directory)
                if branch != assignment["slice_branch"] or not factory.contains(
                    assignment["slice_base"], head, directory
                ):
                    raise ValueError(f"{wid} 已不在原工作树分支。")
            worker.status, worker.report = "interrupted", None
            if wid not in runtime._interrupted:
                runtime._interrupted.append(wid)
        workers = "、".join(self.owners)
        cause = "余额" if self.kind == "balance_required" else "连接"
        runtime._mailbox(runtime._root_id).put(
            {
                "kind": "progress",
                "sender": "宿主",
                "text": f"模型{cause}中断后，{workers} 已从原快照恢复，原负责人继续处理任务。无需再次派发这些项。",
            }
        )


def verify_checkpoint(tasks, directory, state, run, view, at, kind):
    finish = view.finished
    if (
        not finish
        or root_delivery_outcome(view).get(_CHECKPOINTS[kind][0]) != at
        or not finish.get("candidate_sha256")
    ):
        raise ValueError("模型中断记录不匹配或缺少原文件快照。")
    if (
        not state
        or state.get("active_run_id")
        or state.get("dot_batch_id")
        or (state.get("last_rejection") or {}).get("run_id") != run.name
        or any(v["run_id"] == run.name for v in state.get("versions", []))
        or (run / "project-version.json").exists()
        or tasks._project(directory.name).get("archived")
    ):
        raise ValueError("原项目已交接或已签收，不能恢复这次中断。")
    attempt = read_attempt(directory, directory.name, run.name)
    session = tasks.sessions.session_for_run(run.name)
    if (
        not session
        or session.get("id") != state.get("session_id")
        or session.get("project_id") != directory.name
        or attempt.get("part_id")
        or (attempt.get("pinned_base") or {}).get("base_mode") != "working-directory"
    ):
        raise ValueError("原项目、会话或运行范围不一致。")
    source = tasks.source_path(state["source"])
    bound = view.current_root().get("workspace_path")
    if not bound or Path(bound) != source or source.resolve() != source:
        raise ValueError("项目目录已变化，未恢复。")
    snapshot = run / "workspace"
    if (
        not snapshot.is_dir()
        or snapshot.resolve() != snapshot
        or tree_sha256(snapshot) != finish["candidate_sha256"]
    ):
        raise ValueError("中断时的工作目录快照不可用。")
    keep = [name for name, digest in tree_manifest(snapshot) if digest]
    if (
        tree_sha256(source, ignore=input_filter(source, use_git=True, verified_outputs=keep))
        != finish["candidate_sha256"]
    ):
        raise ValueError("中断后项目文件已变化，请核对差异后发起新任务。")
    workers = tuple(wid for wid, row in view.workers.items() if model_interruption(row, view) == kind)
    checkpoint = ModelCheckpoint(source, at, workers, kind)
    base = {key: attempt.get(key) for key in ("base_run_id", "base_sha256")}
    return checkpoint, {**base, "base_mode": "working-directory"}


def resume_after_interruption(manager, run_id, kind, stamp):
    tasks = getattr(manager, "project_tasks", None)
    if not tasks or not MAINTENANCE_RUN.fullmatch(run_id):
        raise ValueError("仅支持绑定的项目任务。")
    run = manager.runs_root.resolve() / run_id
    if not run.is_dir() or run.resolve() != run:
        raise ValueError("原运行目录不可用。")
    marker = read_workspace_binding(run) or {}
    if marker.get("mode") != "live":
        raise ValueError("仅可恢复原本地工作目录。")
    directory = tasks._directory(marker.get("project_id"))
    view = project_worker_events(EventLog.iter_existing(run))
    if root_delivery_outcome(view).get(_CHECKPOINTS[kind][0]) != stamp:
        raise ValueError("模型中断记录已变化。")
    if not directory.is_dir() or directory.resolve() != directory:
        raise ValueError("项目原记录不可用。")
    if kind == "balance_required":
        require_balance()
    with tasks._transaction(directory):
        state = tasks._state(directory)
        checkpoint, base = verify_checkpoint(tasks, directory, state, run, view, stamp, kind)
        with claim_project_directory(directory, checkpoint.source):
            # The old evidence remains immutable. A later successful close must freeze a new candidate.
            archive = Path(mkdtemp(dir=run, prefix="interruption-"))
            old = run / "workspace"
            saved = archive / "workspace"
            if archive.resolve().parent != run or old.resolve() != old or saved.resolve() != saved:
                raise ValueError("中断快照位置已变化。")
            accepted = False
            old.rename(saved)
            try:
                write_project_state(
                    directory / "binding.json", {**state, "active_run_id": run.name, "active_base": base}
                )
                accepted = manager._resume_finished(run.name, checkpoint=checkpoint)
                return accepted
            finally:
                if not accepted:
                    write_project_state(directory / "binding.json", state)
                    if not old.exists() and saved.resolve() == saved and old.resolve() == old:
                        saved.rename(old)
