"""Event projection for published requirements. The Worker remains the only delivery owner."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class TaskBoard:
    batches: dict = field(default_factory=dict)
    cards: dict = field(default_factory=dict)
    owners: dict = field(default_factory=dict)
    merged: set = field(default_factory=set)

    def apply(self, event):
        kind = event["type"]
        if kind == "board_published":
            key = event["batch"]
            self.batches[key] = event
            for item in event["cards"]:
                self.cards[item["id"]] = {**item, "batch": key, "parent": event["worker_id"], "revision": 1}
        elif kind == "task_claimed":
            key = event["work_id"]
            self.owners[key] = event["worker_id"]
            # Single-Worker history omits its parent’s publication.
            if key in self.cards:
                self.cards[key].update(revision=event["revision"], claimed_at=event["ts"])
        elif kind == "worker_created" and (binding := event.get("dispatch_preflight")):
            if binding.get("replaces") and (key := binding.get("work_id")) in self.cards:
                self.owners[key] = event["worker_id"]
        elif kind == "slice_merged" or (kind == "slice_reconciled" and event.get("decision") == "integrated"):
            self.merged.add((event.get("owner"), event.get("owner_delivery", 1)))

    def is_merged(self, key, workers):
        who = self.owners.get(key)
        if who is None or who not in workers:
            return False
        row = workers[who]
        if isinstance(row, dict):
            return (
                (who, row["delivery"]) in self.merged
                and row["status"] == "done"
                and not row.get("awaiting_followup")
            )
        return (who, row.delivery) in self.merged and row.status == "done"

    def ready(self, card, workers):
        return card["id"] not in self.owners and all(self.is_merged(dep, workers) for dep in card["after"])

    def open_for(self, parent):
        return [
            card
            for key, card in list(self.cards.items())
            if card["parent"] == parent and key not in self.owners
        ]

    def rows(self, workers, *, parent=None, batch=None):
        rows = []
        for key, card in list(self.cards.items()):
            if (parent and card["parent"] != parent) or (batch and card["batch"] != batch):
                continue
            owner = self.owners.get(key)
            state = "ready" if self.ready(card, workers) else "blocked"
            if owner:
                record = workers.get(owner)
                status = record["status"] if isinstance(record, dict) else getattr(record, "status", None)
                state = (
                    "merged"
                    if self.is_merged(key, workers)
                    else "delivered"
                    if status == "done"
                    else "repair"
                    if status in ("failed", "killed", "interrupted")
                    else "claimed"
                )
            rows.append(
                {
                    "workId": key,
                    "parent": card["parent"],
                    "batch": card["batch"],
                    "owner": owner,
                    "title": card["task"],
                    "state": state,
                    "revision": card["revision"],
                    "claimedAt": card.get("claimed_at"),
                    "after": card["after"],
                    "writeScopes": card["write_scopes"],
                    "targets": [case["name"] for case in card["acceptance_cases"]],
                }
            )
        return rows


def change(runtime, kind, **fields):
    """Serialize state and journal together. A partially written log never grants ownership."""
    with runtime._lock:
        event = runtime.log.append(kind, **fields)
        runtime._board.apply(event)
        return event
