"""Reserve signatures for the Worker templates that actually produce them."""
from __future__ import annotations

import pytest

from forchat.primitives import EventLog, Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build


def _runtime(tmp_path, turns=()):
    registry = build()
    workflow = WorkflowDef.from_dict({
        "name": "owner-keys", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "Coordinate delivery", "can_spawn": ["delivery", "build"],
                     "tools": ["spawn", "report"]},
            "delivery": {"role": "Coordinate the build", "tools": ["report"]},
            "build": {"role": "Run the build", "tools": ["bash", "report"],
                      "dispatch_acceptance": "commands", "owner_stages": {"owner:build": {"build": []}}},
        },
    }, tmp_path, known_tools=set(registry))
    return Runtime(workflow, FakeProvider(turns), tmp_path / "run", external_tools=registry,
                   workspace=RunWorkspace.at(tmp_path / "workspace"))


def test_dispatch_reserves_build_key_for_the_build_worker(tmp_path):
    rejected = tool_chunks([("spawn", {"template": "delivery", "task": "Coordinate", "dedupe_key": "owner:build"})])
    admitted = tool_chunks([("spawn", {"template": "delivery", "task": "Coordinate",
                                       "dedupe_key": "owner:delivery", "wait": True})])
    finished = tool_chunks([("report", {"verdict": "PASS", "summary": "Done"})])
    runtime = _runtime(tmp_path, [rejected, admitted, finished, finished])
    try:
        assert runtime.start("Deliver the build").status == "done"
        refusal, = runtime.log.query(type="spawn_rejected")
        assert refusal["reason"] == "reserved_owner_key"
        assert runtime._spawn_keys == {"owner:delivery": "n002-delivery"}
    finally:
        runtime.log.close()


@pytest.mark.parametrize("legacy", [True, False])
def test_restore_retains_wrong_owner_worker_without_reserving_build_key(tmp_path, legacy):
    root, coordinator = "n001-root", "n002-delivery"
    facts = {"template": "delivery", "task": "Coordinate", "dedupe_key": "owner:build"}
    directory = tmp_path / "run"
    log = EventLog(directory)
    try:
        log.append("worker_created", worker_id=root, template="root", task="Release", parent=None)
        if legacy:
            log.append("tool_call", worker_id=root, tool="spawn", arguments=facts)
        created = {"template": facts["template"], "task": facts["task"]} if legacy else facts
        log.append("worker_created", worker_id=coordinator, parent=root, **created)
    finally:
        log.close()

    restored = _runtime(tmp_path)
    try:
        worker = restored.workers[coordinator]
        assert (worker.parent_id, worker.task, worker.delivery) == (root, "Coordinate", 1)
        assert "owner:build" not in restored._spawn_keys
        assert len(restored.log.query(type="worker_created")) == 2
    finally:
        restored.scheduler.shutdown()
        restored.log.close()
