"""Automatic context views must preserve the durable result and Worker-only readback."""

import re

import pytest

from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build


def reader(tmp_path, respond, *, name="run", **kwargs):
    tools = build()
    wf = WorkflowDef.from_dict(
        {
            "name": "views",
            "entry": "reader",
            "limits": {"shared_workspace": True},
            "workers": {
                "reader": {
                    "role": "Extract data.",
                    "tools": ["read", "report"],
                    "explicit_tools": True,
                    "max_rounds": 12,
                }
            },
        },
        tmp_path,
        known_tools=set(tools),
    )
    rt = Runtime(
        wf,
        FakeProvider(respond),
        tmp_path / name,
        external_tools=tools,
        workspace=RunWorkspace.at(tmp_path / "project"),
        **kwargs,
    )
    try:
        worker = rt.start("read and recover")
    finally:
        rt.log.close()
    return rt, worker


def test_current_oversize_result_keeps_raw_log_and_paginates_omitted_text(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    body = "HEAD " + "x" * 10500 + " MIDDLE_KEEP " + "y" * 11500 + " TAIL"
    (folder / "value").write_text(body, encoding="utf8")
    seen = []

    def respond(messages):
        replies = [m["content"] for m in messages if m["role"] == "tool"]
        if not replies:
            return tool_chunks([("read", {"path": "value"})])
        seen.append(replies[-1])
        if len(replies) == 1:
            ref = re.search(r'"result":"([a-f0-9]+)"', replies[-1])
            return tool_chunks([("compress", {"result": ref.group(1) if ref else "missing", "offset": 10080})])
        return tool_chunks([("report", {"summary": "checked", "verdict": "PASS"})])

    rt, worker = reader(tmp_path, respond)
    assert worker.status == "done"
    assert len(seen[0]) <= 12000 and "HEAD" in seen[0] and "TAIL" in seen[0]
    assert "MIDDLE_KEEP" not in seen[0] and "MIDDLE_KEEP" in seen[1]
    raw = next(e for e in rt.log.iter_events("tools") if e["type"] == "tool_result")
    assert body in raw["result"] and raw["result_ref"] in seen[0]
    assert rt.log.query(type="tool_result_pruned") and not rt.log.query(type="context_compacted")


def test_under_pressure_prune_old_pairs_before_calling_summary_model(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_CONTEXT_CHARS", "44000")
    folder = tmp_path / "project"
    folder.mkdir()
    for index in range(7):
        (folder / str(index)).write_text(
            f"{index}-head " + "x" * 6050 + f" {index}-middle {index}-tail", encoding="utf8"
        )
    turns = []

    def respond(messages):
        turns.append([m["content"] for m in messages if m["role"] == "tool"])
        if len(turns) <= 7:
            return tool_chunks([("read", {"path": str(len(turns) - 1)})])
        return tool_chunks([("report", {"summary": "ok", "verdict": "PASS"})])

    rt, w = reader(tmp_path, respond)
    assert len(turns) == 8 and w.status == "done"
    assert len(turns[-1]) == 7
    assert "已裁剪" in turns[-1][0] and "0-head" in turns[-1][0] and "0-tail" in turns[-1][0]
    assert all("已裁剪" not in item for item in turns[-1][-3:])
    assert rt.log.query(type="tool_history_pruned") and not rt.log.query(type="context_compacted")
    saved = rt.load_worker_state(w.id)
    assert [m["content"] for m in saved["messages"] if m["role"] == "tool"][:7] == turns[-1]


@pytest.mark.parametrize("exit_code", [0, 1])
def test_terminal_receipt_keeps_full_returned_stream_while_model_view_is_bounded(tmp_path, exit_code):
    import sys

    from forchat.isolation import LocalDevelopment

    tools = build()
    wf = WorkflowDef.from_dict(
        {
            "name": "output",
            "entry": "work",
            "limits": {"shared_workspace": True},
            "workers": {
                "work": {"role": "Read the stream.", "tools": ["bash", "report"], "explicit_tools": True}
            },
        },
        tmp_path,
        known_tools=set(tools),
    )
    replies = []

    def respond(messages):
        if len(messages) == 2:
            code = f"print('HEAD'+'x'*9000+'CENTER'+'y'*9000+'TAIL'); raise SystemExit({exit_code})"
            return tool_chunks([("bash", {"command": [sys.executable, "-c", code]})])
        replies.append(messages[-1]["content"])
        return tool_chunks([("report", {"verdict": "PASS", "summary": "checked"})])

    rt = Runtime(
        wf,
        FakeProvider(respond),
        tmp_path / "run",
        external_tools=tools,
        workspace=RunWorkspace.at(tmp_path / "project"),
        isolation=LocalDevelopment(),
    )
    try:
        worker = rt.start("Read stream")
    finally:
        rt.log.close()
    assert worker.status == "done"
    record = next(e for e in rt.log.iter_events("tools") if e["type"] == "tool_result")
    assert "x" * 40 + "CENTER" + "y" * 40 in record["result"]
    limit = 12000 if exit_code else 8000
    assert record["result_ref"] in replies[0] and len(replies[0]) <= limit
    assert (record["action_result"] == "command_failed") is bool(exit_code)
    assert f"exit={exit_code}" in replies[0] and "TAIL" in replies[0] and "CENTER" not in replies[0]
    if exit_code:
        assert not worker.compression.get("prunable")


def test_result_locator_cannot_be_used_by_another_worker(tmp_path):
    tools = build()
    wf = WorkflowDef.from_dict(
        {
            "name": "scope",
            "entry": "root",
            "limits": {"shared_workspace": True},
            "workers": {
                "root": {"role": "Keep output", "tools": ["read", "spawn", "report"], "can_spawn": ["child"]},
                "child": {"role": "Read reference", "tools": ["report"], "explicit_tools": True},
            },
        },
        tmp_path,
        known_tools=set(tools),
    )
    space = RunWorkspace.at(tmp_path / "input")
    (space.root / "only.txt").write_text("sensitive copy " + "0" * 11000, encoding="utf8")
    ref, results = [], []

    def respond(messages):
        if "模板 child" in messages[0]["content"]:
            if not any(m["role"] == "tool" for m in messages):
                return tool_chunks([("compress", {"result": ref[0]})])
            results.append(messages[-1]["content"])
        elif not ref:
            if not any(m["role"] == "tool" for m in messages):
                return tool_chunks([("read", {"path": "only.txt"})])
            ref.append(re.search(r'"result":"([a-f0-9]+)"', messages[-1]["content"])[1])
            return tool_chunks(
                [("spawn", {"template": "child", "task": "Read only your own receipts", "wait": True})]
            )
        return tool_chunks([("report", {"verdict": "PASS", "summary": "done"})])

    rt = Runtime(wf, FakeProvider(respond), tmp_path / "run", workspace=space, external_tools=tools)
    try:
        rt.start("Verify isolation")
    finally:
        rt.log.close()
    assert len(results) == 1 and "找不到本 Worker" in results[0]
    assert "sensitive copy" not in str(results)
