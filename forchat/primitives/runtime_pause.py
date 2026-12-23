"""Cooperative run pause and exclusive handoff of one Worker's command session."""
from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .store import EventLog
    from .types import WorkerInstance


class PauseMixin:
    log: EventLog

    def _init_pause(self) -> None:
        self._pause_event = threading.Event()
        self._pause_event.set()

    @property
    def paused(self) -> bool:
        return not self._pause_event.is_set()

    def pause_all(self) -> bool:
        if not self._pause_event.is_set():
            return False
        self._pause_event.clear()
        self.log.append("pause_requested")
        return True

    def resume_all(self) -> bool:
        if self._pause_event.is_set():
            return False
        self._pause_event.set()
        self.log.append("resume_requested")
        return True


def wait_for_control(runtime, worker: WorkerInstance, messages: list[dict] | None = None) -> None:
    """Honor both pause scopes before authorizing the next model or tool operation."""
    channel = None
    if getattr(runtime, "worker_workspace", None):
        from ..powershell_session import worker_shell

        shell = worker_shell()
        channel = shell.terminal if shell else None
    while runtime.paused or (channel and channel.control == "requested"):
        if runtime._worker_interrupt_reason(worker):
            return
        if channel and channel.control == "requested":
            _transfer_terminal(runtime, worker, channel)
        else:
            runtime._pause_event.wait(.1)
    if channel and messages is not None and (channel.notice or channel.edit_notice):
        # Keep a tool batch contiguous. Neither operator commands nor output go to the provider.
        messages.append({"role": "user", "content": (
            f"用户已交还终端，接管期间执行了 {channel.notice} 条命令。"
            + (f"工作区内有 {channel.edit_notice} 次文件或 Git 操作。" if channel.edit_notice else "")
            + "请核对当前工作目录和文件变化，再继续原需求。手动操作不能代替验收。"
        )})
        channel.notice = 0
        channel.edit_notice = 0


def _transfer_terminal(runtime, worker: WorkerInstance, channel) -> None:
    runtime._charge_worker_wall(worker)
    worker.wall_charge_at = None
    try:
        count = channel.checkpoint(
            lambda: runtime._worker_interrupt_reason(worker),
            lambda: runtime._beat(worker.id),
            lambda: runtime.log.append("worker_terminal_taken", worker_id=worker.id, delivery=worker.delivery),
        )
    finally:
        worker.wall_charge_at = time.time()
    if count is None:
        return
    changes = channel.workspace_changes
    runtime.log.append("worker_terminal_returned", worker_id=worker.id,
                       delivery=worker.delivery, manual_commands=count, workspace_changes=changes)
    if count or changes:
        runtime._invalidate_workspace_checks(worker, "bash")
        channel.notice += count
        channel.edit_notice += changes
