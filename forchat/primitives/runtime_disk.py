"""Tool-boundary workspace disk budget."""
from __future__ import annotations

from ..run_guard import ResourceBlocked, ensure_workspace_budget
from .runtime_host import ExecutionHost


class DiskGuardMixin(ExecutionHost):
    def _enforce_disk_budget(self) -> str | None:
        limit = getattr(self, "disk_limit_mb", 0)
        root = getattr(getattr(self, "workspace", None), "root", None)
        if not limit or root is None:
            return None
        try:
            used = ensure_workspace_budget(root, limit)
        except ResourceBlocked as exc:
            self.log.append("run_disk_exceeded", error=str(exc))
            self.stop_all()
            return f"错误：{exc}；已请求停止 run"
        self.log.append("run_disk_used", mb=used, limit_mb=limit)
        return None
