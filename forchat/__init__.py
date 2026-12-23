"""ForChat application composition and compatibility with published examples."""

from . import primitives

__version__ = "0.1.0"


def _legacy_workflow_export(name):
    """Old clients imported the four high-level entry points from primitives."""
    if name not in {"Runtime", "WorkflowDef", "WorkflowError", "WorkerTemplate"}:
        raise AttributeError(name)
    from . import workflows

    return getattr(workflows, name)


# Expose the previous names only on demand. Loading primitives never starts a workflow.
setattr(primitives, "__getattr__", _legacy_workflow_export)
