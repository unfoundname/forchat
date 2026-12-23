"""Conversation turns reuse the scheduled worker tool loop."""
from __future__ import annotations

import copy
import json
import time
from pathlib import Path

from forchat.policy import Policy
from forchat.primitives.store import EventLog
from forchat.providers import FakeProvider, tool_chunks
from forchat.server_manager import RunManager
from forchat.tool_bridge import build


def test_interaction_streams_tools_with_conversation_roles_and_reasoning(tmp_path):
    package = tmp_path / "workflow.json"
    package.write_text(json.dumps({
        "name": "discussion-test", "version": 1, "entry": "agent",
        "limits": {"max_concurrent": 1, "max_total_workers": 1, "shared_workspace": True},
        "workers": {"agent": {"role": "Use tools to answer. End with report.",
                              "tools": ["read", "report"], "can_spawn": []}},
    }), encoding="utf-8")
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "fixture.txt").write_text("tool output fixture", encoding="utf-8")
    deltas = []
    captured = []

    class RecordingProvider(FakeProvider):
        def stream(self, model, messages, tools=None):
            captured.append((model, copy.deepcopy(messages), {tool["function"]["name"] for tool in tools}))
            return super().stream(model, messages, tools)

    def respond(messages):
        if messages[-1]["role"] == "user":
            return [
                {"choices": [{"delta": {"reasoning_content": "tool round thinking"}}]},
                *tool_chunks([("read", {"path": "fixture.txt"})]),
            ]
        assert messages[-1]["role"] == "tool"
        assert "tool output fixture" in messages[-1]["content"]
        assert messages[-2]["reasoning_content"] == "tool round thinking"
        return [
            {"choices": [{"delta": {"content": "The tool returned fixture text."}}]},
            *tool_chunks([("report", {"verdict": "PASS", "summary": "Finished the conversation turn."})]),
        ]

    manager = RunManager(
        tmp_path / "runs", tmp_path / "workflows", lambda: RecordingProvider(respond),
        external_tools_factory=build, guard=Policy(tmp_path).check,
    )
    messages = [
        {"role": "user", "content": "Keep roles in the previous history."},
        {"role": "assistant", "content": "Acknowledged.", "reasoning_content": "Previous reasoning."},
        {"role": "user", "content": "Read fixture.txt."},
    ]
    interaction = manager.start_interaction(
        package, tmp_path / "private", messages, seed=seed, model="fixture-model",
        on_delta=lambda text, reasoning: deltas.append((text, reasoning)),
    )
    run_dir = Path(interaction["run_dir"])
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        events = list(EventLog.iter_existing(run_dir))
        if events and events[-1]["type"] == "run_finished":
            break
        time.sleep(0.03)
    assert events[-1]["type"] == "run_finished"
    assert events[-1]["status"] == "done"
    assert len(captured) == 2
    assert captured[0][0] == "fixture-model"
    assert captured[0][1][1:] == messages
    assert "Read fixture.txt." not in captured[0][1][0]["content"]
    assert {"read", "report"} <= captured[0][2]
    assert deltas == [("tool round thinking", True), ("The tool returned fixture text.", False)]
    assert [e["tool"] for e in events if e.get("type") == "tool_call"] == ["read", "report"]
    assert manager.list_runs() == []
