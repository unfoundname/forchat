"""Workflow behavior consumed by the shared Worker loop and tools."""
import os
from pathlib import Path

from .definition import WorkflowDef
from .report_guard import fanout_nudge, report_round_mode
from .runtime_tool_effects import _invalidate_workspace_checks
from .runtime_updates import append_updates, checkpoint_context, pending_context, restart_messages
from .self_repair import recover_wait
from .visual_evidence import captured_states, explain_capture_source
from .workflow_gates import manages_project_commands


class WorkflowBehavior:
    """Application-side decisions, kept out of the reusable execution protocol."""

    wf: WorkflowDef
    _round_mode = report_round_mode
    _before_step = fanout_nudge
    _resume_pending = recover_wait
    _restart_messages = restart_messages
    _checkpoint_context = checkpoint_context
    _append_updates = append_updates
    _pending_context = pending_context
    _invalidate_workspace_checks = _invalidate_workspace_checks

    def _coalesce_commands(self, worker):
        return not worker.parent_id and manages_project_commands(self.wf)

    @staticmethod
    def _file_location(worker, path):
        """Only the checkout bound to this assignment participates in file reuse."""
        binding = worker.dispatch_preflight or {}
        checkout, base = binding.get("slice_checkout"), binding.get("slice_base")
        if not (checkout and base and isinstance(path, str) and path):
            return None
        root = Path(worker.workspace_path)
        tree = root / checkout
        try:
            relative = Path(os.path.normpath(root / path)).relative_to(tree)
        except ValueError:
            return None
        return [str(tree), base], relative.as_posix()

    def _capture_result(self, worker, result, status):
        status.update(captured_states(self, worker, result))
        return explain_capture_source(worker, result, status) if status.get("rendered") else result
