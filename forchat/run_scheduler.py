"""Run queue: global/per-workflow concurrency limits and a simple priority queue."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable


@dataclass
class RunTicket:
    id: str
    workflow: str
    runtime: Any
    goal: str
    priority: int = 0
    enqueue_order: int = 0
    paused: bool = False
    resume_options: dict | None = None
    resume_input: tuple[str, int] | None = None
    initial_messages: tuple[dict[str, Any], ...] = ()
    on_finished: Callable[[Path], None] | None = None


class RunScheduler:
    def __init__(self, max_active: int = 100, max_per_workflow: int = 100) -> None:
        self.max_active = max(1, int(max_active))
        self.max_per_workflow = max(1, int(max_per_workflow))
        self.queued: list[RunTicket] = []
        self.active: dict[str, RunTicket] = {}
        self.active_by_workflow: dict[str, int] = {}
        self._next_order = 0

    def add(self, ticket: RunTicket) -> None:
        if ticket.id in self.active or any(item.id == ticket.id for item in self.queued):
            raise ValueError("run already queued or executing")
        self._next_order += 1
        ticket.enqueue_order = self._next_order
        self.queued.append(ticket)

    def cancel(self, run_id: str) -> RunTicket | None:
        for index, ticket in enumerate(self.queued):
            if ticket.id == run_id:
                return self.queued.pop(index)
        return None

    def take_ready(self) -> list[RunTicket]:
        ready: list[RunTicket] = []
        for ticket in sorted(self.queued, key=lambda item: (-item.priority, item.enqueue_order)):
            if ticket.paused:
                continue
            if len(self.active) >= self.max_active:
                break
            if self.active_by_workflow.get(ticket.workflow, 0) >= self.max_per_workflow:
                continue
            self.queued.remove(ticket)
            self.active[ticket.id] = ticket
            self.active_by_workflow[ticket.workflow] = self.active_by_workflow.get(ticket.workflow, 0) + 1
            ready.append(ticket)
        return ready

    def finish(self, ticket: RunTicket) -> None:
        self.active.pop(ticket.id, None)
        count = self.active_by_workflow.get(ticket.workflow, 0) - 1
        if count > 0:
            self.active_by_workflow[ticket.workflow] = count
        else:
            self.active_by_workflow.pop(ticket.workflow, None)

    def pause(self, run_id: str) -> bool:
        for ticket in self.queued:
            if ticket.id == run_id:
                ticket.paused = True
                return True
        return False

    def defer(self, ticket: RunTicket) -> None:
        """Return an unstarted reservation to the queue as a new launch ticket."""
        self.finish(ticket)
        self.queued.append(replace(ticket, paused=True))

    def resume(self, run_id: str) -> bool:
        for ticket in self.queued:
            if ticket.id == run_id:
                ticket.paused = False
                return True
        return False

    def snapshot(self, running: set[str] | None = None) -> dict[str, Any]:
        active = self.active.keys() if running is None else self.active.keys() & running
        waiting = [item for key, item in self.active.items() if key not in active] + self.queued
        return {
            "active": len(active),
            "queued": len(waiting),
            "max_active": self.max_active,
            "max_per_workflow": self.max_per_workflow,
            "active_runs": sorted(active),
            "queued_runs": [{"id": item.id, "workflow": item.workflow, "paused": item.paused}
                            for item in waiting],
        }
