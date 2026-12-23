"""A model batch may overlap safe operations while preserving the host's commit order."""

import json
import threading
from contextvars import ContextVar

from forchat.isolation import workspace
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks


def fixture(tmp_path, external, batches, **options):
    workflow = WorkflowDef.from_dict(
        {
            "name": "batch",
            "entry": "work",
            "limits": {"shared_workspace": True},
            "workers": {
                "work": {
                    "role": "Handle the batch.",
                    "explicit_tools": True,
                    "tools": [*external, "report"],
                    "max_rounds": 8,
                }
            },
        },
        tmp_path,
        known_tools=set(external),
    )
    requests = []

    def respond(messages):
        requests.append([m.copy() for m in messages])
        return tool_chunks(batches[len(requests) - 1])

    rt = Runtime(
        workflow,
        FakeProvider(respond),
        tmp_path / "run",
        external_tools=external,
        workspace=RunWorkspace.at(tmp_path / "workspace"),
        **options,
    )
    try:
        worker = rt.start("ordered parallel observations")
    finally:
        rt.log.close()
    return rt, worker, requests


def tool(name, invoke):
    return ({"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}, invoke)


def test_safe_tools_overlap_but_mutations_are_barriers_and_responses_stay_ordered(tmp_path):
    barrier = threading.Barrier(2, timeout=2)
    completed = []
    second = threading.Event()
    inherited = ContextVar("test_context", default="missing")

    def safe(raw):
        i = json.loads(raw)["i"]
        assert workspace() == tmp_path / "workspace" and inherited.get() == "captured"
        if i in (1, 2):
            barrier.wait()
            if i == 2:
                completed.append(i)
                second.set()
            else:
                assert second.wait(1)
                completed.append(i)
        else:
            assert completed[-1] == "edit"
            completed.append(i)
        return f"value {i}"

    safe.parallel_safe = True

    def edit(raw):
        assert completed == [2, 1]
        completed.append("edit")
        return "saved"

    tools = {"safe": tool("safe", safe), "mutation": tool("mutation", edit)}
    token = inherited.set("captured")
    try:
        rt, worker, requests = fixture(
            tmp_path,
            tools,
            [
                [("safe", {"i": 1}), ("safe", {"i": 2}), ("mutation", {}), ("safe", {"i": 3})],
                [("report", {"verdict": "PASS", "summary": "ok"})],
            ],
        )
    finally:
        inherited.reset(token)
    assert completed == [2, 1, "edit", 3]
    assert worker.status == "done"
    assert [m["content"] for m in requests[-1] if m["role"] == "tool"] == [
        "value 1",
        "value 2",
        "saved",
        "value 3",
    ]
    assert [r["tool_call_id"] for r in rt.log.query(type="tool_result")[:4]] == [
        "call_1",
        "call_2",
        "call_3",
        "call_4",
    ]
    assert len(rt.log.query(type="tools_parallel")) == 1


def test_configured_parallelism_caps_live_calls_and_preserves_each_error_slot(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_TOOL_CONCURRENCY", "2")
    both = threading.Barrier(2, timeout=2)
    state = {"active": 0, "peak": 0}
    lock = threading.Lock()

    def read(raw):
        i = json.loads(raw)["i"]
        with lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
        try:
            both.wait()
            if i == 3:
                raise RuntimeError("read 3 failed")
            return str(i)
        finally:
            with lock:
                state["active"] -= 1

    read.parallel_safe = True
    rt, worker, requests = fixture(
        tmp_path,
        {"local": tool("local", read)},
        [
            [("local", {"i": i}) for i in range(6)],
            [("report", {"verdict": "PASS", "summary": "ok"})],
        ],
    )
    assert worker.status == "done" and state == {"active": 0, "peak": 2}
    replies = [m for m in requests[1] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in replies] == [f"call_{i + 1}" for i in range(6)]
    assert [m["content"] for m in replies[:3] + replies[4:]] == ["0", "1", "2", "4", "5"]
    assert "read 3 failed" in replies[3]["content"]
    assert all(e["width"] == 2 for e in rt.log.query(type="tools_parallel"))
