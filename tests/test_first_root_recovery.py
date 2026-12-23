"""Recover original root input when a coordinator exits in its first turn."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from test_cold_child_recovery import InlineScheduler
from test_run_scheduler import HoldingPool

from forchat import exec as exec_mod
from forchat.policy import Policy
from forchat.primitives import EventLog, Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.server_manager import RunManager
from forchat.tool_bridge import build
from forchat.workflows import runtime_lifecycle

ROOT = Path(__file__).resolve().parents[1]
TASK = "Deliver the original assignment with independent review"
ROOT_ID = "n001-root"
REVIEWER = "n002-reviewer"
FORK = "My dispatch reasoning must be handed to this reviewer."
ORIGINAL = {"role": "user", "content": [
    {"type": "text", "text": "The original request is to retain this attachment."},
    {"type": "image_url", "image_url": {"url": "data:image/png;base64,YXR0YWNobWVudA=="}},
]}
WRITE = ("write_file", {"path": "first-work.txt", "content": "finished before the coordinator exited"})
READ = ("read", {"path": "inspected.txt"})
SPAWN = ("spawn", {"template": "reviewer", "task": "Check this handoff", "wait": False, "fork_context": True})
PASS = ("report", {"verdict": "PASS", "summary": "Finished with review"})


def _crash(directory, point):
    workspace = RunWorkspace.at(directory / "workspace")
    raw = {
        "name": "root-launch", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "coordinate", "can_spawn": ["reviewer"], "required_review": "reviewer",
                     "tools": ["write_file", "read", "spawn", "wait_workers", "report"],
                     "hooks": {"on_start": [{"action": "notify"}]}},
            "reviewer": {"role": "independent review", "tools": ["report"]},
        },
    }
    (directory / "workflow.json").write_text(json.dumps(raw), encoding="utf-8")
    (workspace.root / "inspected.txt").write_text("before crash", encoding="utf-8")
    tools = build()
    workflow = WorkflowDef.from_dict(raw, directory, known_tools=set(tools))

    def die(*args, **kwargs):
        os._exit(73)

    first_turn = tool_chunks([WRITE, READ, SPAWN])
    first_turn[0]["choices"][0]["delta"]["content"] = FORK
    provider = FakeProvider(die if point == "first-provider" else [first_turn])
    runtime = Runtime(workflow, provider, directory, workspace=workspace, external_tools=tools,
                      guard=Policy(workspace.root).check)
    if point == "before-start":
        runtime._run_worker = die
    else:
        runtime.scheduler.submit = die
    runtime.start(TASK, initial_messages=[ORIGINAL])


@pytest.mark.parametrize("point", ["before-start", "first-provider", "first-dispatch", "conflicting-dispatch",
                                   "unverified-context"])
def test_first_root_recovery_uses_saved_inputs_and_known_work(tmp_path, monkeypatch, point):
    directory = tmp_path / "runs" / "original"
    directory.mkdir(parents=True)
    process = exec_mod.spawn([sys.executable, str(Path(__file__).resolve()), str(directory), point], cwd=ROOT,
                             env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path), "FORCHAT_EVENT_ASYNC": "0"})
    stdout, stderr = process.communicate(timeout=15)
    assert process.returncode == 73, (process.returncode, stdout, stderr)
    assert not (directory / "workers" / f"{ROOT_ID}.jsonl").exists()

    if point == "unverified-context":
        (directory / "workers" / f"{ROOT_ID}.launch.json").write_bytes(b"[]")
        (directory / "workers" / f"{ROOT_ID}.jsonl").write_bytes(b'{"op":"append","messages":[')
    (directory / "workspace" / "inspected.txt").write_text("after crash", encoding="utf-8")
    root_inputs, child_inputs = [], []

    def respond(messages):
        if "模板 reviewer，" in messages[0]["content"]:
            child_inputs.extend(messages)
            return tool_chunks([PASS])
        root_inputs.extend(messages)
        dispatch = ("spawn", {**SPAWN[1], "paths": ["inspected.txt"]}) if point == "conflicting-dispatch" else SPAWN
        return tool_chunks([WRITE, READ, dispatch, ("wait_workers", {"worker_ids": [REVIEWER]}), PASS])

    pool = HoldingPool()
    manager = RunManager(directory.parent, tmp_path, lambda: FakeProvider(respond), thread_pool=pool,
                         external_tools_factory=build)
    monkeypatch.setattr(runtime_lifecycle, "Scheduler", InlineScheduler)
    if point == "unverified-context":
        with pytest.raises(ValueError, match="resumable root snapshot"):
            manager.resume(directory.name)
        assert not pool.tasks and not root_inputs
        return
    assert manager.resume(directory.name, text="Resume without replacing the original assignment") is True
    task, = pool.tasks
    task()

    result = manager.status(directory.name)
    assert result["status"] == "done"
    assert ORIGINAL in root_inputs and TASK in root_inputs[0]["content"]
    assert sum(m["role"] == "user" and "Resume without replacing" in str(m.get("content")) for m in root_inputs) == 1
    events = list(EventLog.iter_existing(directory))
    children = [event["worker_id"] for event in events
                if event["type"] == "worker_created" and event.get("parent") == ROOT_ID]
    assert children == [REVIEWER]
    writes = [event for event in events if event["type"] == "tool_call" and event.get("tool") == "write_file"]
    assert len(writes) == 1
    assert (directory / "workspace" / "first-work.txt").read_text(encoding="utf-8") == WRITE[1]["content"]
    assert len([event for event in events if event["type"] == "hook_action" and event.get("worker_id") == ROOT_ID]) == 1
    reads = [event["result"] for event in EventLog.iter_existing(directory, "tools")
             if event["type"] == "tool_result" and event.get("tool") == "read"]
    assert reads and "after crash" in reads[-1]
    if point in ("first-dispatch", "conflicting-dispatch"):
        context = "\n".join(str(message.get("content")) for message in root_inputs)
        assert REVIEWER in context and "已写入 first-work.txt" in context
        assert any(message.get("content") == FORK for message in child_inputs)
        if point == "first-dispatch":
            assert any(event["type"] == "spawn_deduplicated" and event.get("recovered") for event in events)
        else:
            assert any(event.get("reason") == "prior_dispatch_conflict" for event in events)


if __name__ == "__main__":
    _crash(Path(sys.argv[1]), sys.argv[2])
