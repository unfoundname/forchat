"""Run worker execution inside the current isolation scope."""
from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from typing import Any

from .runtime_host import WorkflowHost


def _local_packages(runtime, worker):
    """Allow a nested implementation self-test to reuse its direct owner's installed CLI."""
    from ..isolation import LocalDevelopment
    from ..node_check_entries import parent_toolchain
    from .candidate_verification import verification_leaf
    from .dispatch_paths import registered_slice
    from .workflow_gates import development_checks

    if (not isinstance(runtime.isolation, LocalDevelopment) or not worker.parent_id
            or not development_checks(runtime.wf, runtime.wf.workers[worker.template])
            or verification_leaf(worker) or not runtime.worktree_factory or not runtime.workspace):
        return nullcontext()
    owner = runtime.workers.get(worker.parent_id)
    binding = worker.dispatch_preflight or {}
    tree, origin = binding.get("slice_checkout"), binding.get("origin_checkout")
    if (not owner or not tree or not origin or worker.scope != [tree] or owner.scope != [origin]
            or (owner.dispatch_preflight or {}).get("slice_checkout") != origin):
        return nullcontext()
    try:
        child, parent = (registered_slice(runtime.worktree_factory, runtime.workspace.root, checkout)
                         for checkout in (tree, origin))
    except (OSError, RuntimeError, ValueError):
        return nullcontext()
    return parent_toolchain(child, parent)


class IsolationMixin(WorkflowHost):
    def _bind_worker_workspace(self, worker: Any):
        factory = getattr(self, "worktree_factory", None)
        workspace = self.workspace
        external_root = workspace is not None and workspace.private_workers_root is not None
        if external_root and (not workspace.root.is_dir() or workspace.root.resolve() != workspace.root):
            raise RuntimeError("original worker workspace has changed")
        bound_root = external_root and worker.parent_id is None
        if worker.workspace_path:
            bound = Path(worker.workspace_path)
            if not bound.is_dir():
                raise RuntimeError(f"worker workspace no longer exists: {bound}")
            if bound_root or (external_root and self.shared_workspace):
                if bound != workspace.root or bound.resolve() != bound:
                    raise RuntimeError("original worker workspace has changed")
                return bound
            if external_root and factory is None:
                if bound != workspace.private_workers_root / worker.id or bound.resolve() != bound:
                    raise RuntimeError("original private workspace has changed")
            validate = getattr(factory, "validate_bound", None)
            if validate is not None and not self.shared_workspace:
                validate(worker.id, bound)
            return bound
        path = None
        if worker.worktree_ref and (factory is None or self.shared_workspace):
            raise RuntimeError("pinned worktree requires its original workspace mode")
        if bound_root:
            path = workspace.root
        elif factory is not None and not getattr(self, "shared_workspace", False):
            tree = factory(worker.id, ref=worker.worktree_ref) if worker.worktree_ref else factory(worker.id)
            path = Path(getattr(tree, "path", tree)).resolve()
            if not path.is_dir():
                raise RuntimeError(f"worker worktree does not exist: {path}")
            self.worktrees.append(tree)
            self.log.append("worker_worktree", worker_id=worker.id, path=str(path))
        elif workspace is not None:
            path = workspace.root if self.shared_workspace else workspace.worker_dir(worker.id)
        if path is not None:
            worker.workspace_path = str(Path(path).resolve())
            self.log.append("workspace_worker", worker_id=worker.id, path=str(path))
        return path

    def _prepare_worker_workspace(self, worker: Any) -> bool:
        from ..secrets_runtime import redact_secrets, secret_scope

        try:
            self._bind_worker_workspace(worker)
        except Exception as exc:  # The factory is supplied by the host.
            with secret_scope(self.secret_values):
                error = redact_secrets(f"{type(exc).__name__}: {exc}")[:800]
            event = "worker_worktree_failed" if self.worktree_factory and not self.shared_workspace else "worker_error"
            self.log.append(event, worker_id=worker.id, delivery=worker.delivery, error=error)
            worker.report = self._fallback_report(worker, f"工作区绑定失败：{error}")
            self._finish(worker, "workspace_unavailable", reported=False)
            return False
        return True

    def _run_worker(self, worker: Any, resume: dict | None = None, run_hooks: bool = True) -> None:
        from ..isolation import isolation_scope, job_scope, memory_scope, workspace_scope
        from ..powershell_session import worker_shell_scope
        from ..primitives.agent_scope import services_for
        from ..secrets_runtime import secret_scope
        from ..visual_mcp import visual_analysis_scope
        from ..worker_browser import worker_browser_scope

        with self._worker_execution(worker):
            if not self._prepare_worker_workspace(worker):
                return
            path = worker.workspace_path or None
            with job_scope(getattr(self, "memory_job", None)):
                with secret_scope(getattr(self, "secret_values", {})):
                    with memory_scope(getattr(self, "memory_mb", None)):
                        workspace_context = (workspace_scope(path, allow_host_paths=self.allow_host_paths)
                                             if path is not None else nullcontext())
                        with workspace_context, worker_browser_scope(), visual_analysis_scope(), _local_packages(self, worker):
                            def stopped():
                                return self._worker_interrupt_reason(worker) is not None

                            previews = getattr(self, "previews", None)
                            factory = getattr(self, "worker_workspace", None)
                            with isolation_scope(getattr(self, "isolation", None)), (
                                factory(worker) if factory else nullcontext()
                            ) as desk:
                                owner = previews.scope(worker, stopped, desk.id if desk else None) if previews else nullcontext()
                                # The terminal reaps its driver before the preview scope sweeps leftovers.
                                with owner, worker_shell_scope(stopped, bind=desk.bind if desk else None,
                                                               provider=services_for(self,worker).terminal):
                                    self._run_worker_inner(worker, resume=resume, run_hooks=run_hooks)
