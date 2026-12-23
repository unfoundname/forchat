"""Versioned reads in genuine task-board checkouts, using the normal tool pipeline."""

import json
import os
from contextlib import ExitStack
from hashlib import sha256
from types import SimpleNamespace

import pytest
from _support import git
from test_requirement_driven import _dispatch
from test_shared_task_board import _close, _invoke, _publisher, _runtime

from forchat.isolation import workspace_scope
from forchat.primitives.agent_scope import AgentScope
from forchat.primitives.runtime_tool_pipeline import execute_batch

SOURCE = ("private line " * 32 + "\r\n" + "interface " * 24 + "\r\n").encode()


@pytest.fixture
def board(tmp_path, monkeypatch):
    rt = _runtime(tmp_path)
    monkeypatch.setattr(rt, "_submit", lambda worker: None)
    root = _publisher(rt)
    project = rt.workspace.root
    (project / "api.txt").write_bytes(SOURCE)
    git(project, "add", "--", "api.txt")
    git(project, "commit", "-m", "contract")
    try:
        reply = _invoke(rt, root, "dispatch", pool=["work", "work"],
                        children=[_dispatch("one"), _dispatch("two")], shared="api.txt")
        assert len(rt.workers) == 3, reply
        with ExitStack() as stack, workspace_scope(project):
            owners = []
            for worker, task in zip(list(rt.workers.values())[1:], ("one", "two")):
                rt._bind_worker_workspace(worker)
                tpl = rt.wf.workers[worker.template]
                messages = rt._initial_messages(worker, tpl)
                assert worker.dispatch_preflight["slice_base"] in messages[0]["content"]
                assert "派工提交是起点" in messages[0]["content"]
                assert "共享开发按能力填顶层 pool" in messages[0]["content"]
                assert "children 各写 template" not in messages[0]["content"]
                agent = stack.enter_context(AgentScope(rt, worker, tpl, None))
                tree = project / worker.dispatch_preflight["slice_checkout"]
                item = SimpleNamespace(rt=rt, agent=agent, tpl=tpl, messages=messages, file=tree / "api.txt")
                assert "已认领" in _turn(item, ("board", {"action": "claim", "choices": [task]}))[0]
                owners.append(item)
            yield owners
    finally:
        _close(rt)


def _turn(item, *queries):
    # Like a provider that starts tool IDs over on each turn.
    calls = [{"name": name, "id": f"call_{i}", "arguments": json.dumps(args)}
             for i, (name, args) in enumerate(queries)]
    item.messages.append({"role": "assistant", "content": "", "tool_calls": [
        {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}}
        for c in calls
    ]})
    replies, _ = execute_batch(item.agent, item.tpl, calls, item.messages, source="model",
                               report_only=False, recovery=None)
    return [r["content"] for r in replies]


def _read(**args):
    return "read", {"path": "api.txt", **args}


def test_unchanged_reads_keep_raw_receipts_and_let_models_request_exact_lines(board):
    a, b = board
    first, same = _turn(a, _read(), _read(path="./api.txt"))
    assert "private line" in first and "未变" in same
    assert "private line" not in same and len(same) < len(first)
    assert "private line" in _turn(b, _read())[0]
    assert "private line" in _turn(a, _read(limit=1))[0]
    assert "private line" in _turn(a, _read(format="lines"))[0]
    exact = json.loads(_turn(a, _read(format="json"))[0])
    assert exact == {"complete": True, "text": a.file.read_text(encoding="utf8")}
    records = [r for r in a.rt.log.iter_events("tools") if r["type"] == "tool_result" and r["tool"] == "read"]
    assert all("private line" in r["result"] for r in records)
    assert all(r["value"]["sha256"] == sha256(a.file.read_bytes()).hexdigest() for r in records)
    events = a.rt.log.query(type="tool_result_pruned")
    assert len(events) == 1 and events[0]["reason"] == "unchanged_read"
    assert "private line" not in str(events) and not a.rt.log.query(type="fanout_nudge")


def test_same_git_head_and_mtime_cannot_mask_a_different_working_copy(board):
    a, b = board
    _turn(a, _read(limit=1))
    head = git(a.file.parent, "rev-parse", "HEAD")
    stat = a.file.stat()
    # Change bytes outside the portion returned, leaving even the length unchanged.
    a.file.write_bytes(a.file.read_bytes().replace(b"interface", b"different"))
    os.utime(a.file, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert git(a.file.parent, "rev-parse", "HEAD") == head
    assert a.file.stat().st_size == stat.st_size and a.file.stat().st_mtime_ns == stat.st_mtime_ns
    assert "不匹配" in _turn(a, ("write", {"path": "api.txt", "content": "stale"}))[0]
    assert b"different" in a.file.read_bytes()
    refreshed = _turn(a, _read(limit=1))[0]
    assert "已变" in refreshed and "private line" in refreshed
    assert "未变" in _turn(a, _read(limit=1))[0]
    edit = ("edit", {"path": "api.txt", "old_string": "different", "new_string": "repaired", "replace_all": True})
    assert "已编辑" in _turn(a, edit)[0]
    assert "已写入" in _turn(a, ("write", {"path": "api.txt", "content": "done"}))[0]
    assert a.file.read_bytes() == b"done" and b"interface" in b.file.read_bytes()
    assert "已写入" in _turn(b, ("write", {"path": "fresh.txt", "content": "first"}))[0]


def test_only_visible_content_is_reused_after_compaction_and_trimming(board):
    a, _ = board
    first = _turn(a, _read())[0]
    a.messages[-1]["content"] = "[history pruned]"
    assert _turn(a, _read())[0] == first
    folded = _turn(a, ("compress", {"ranges": [{"start": 2, "end": 3, "summary": "interface checked"}]}))[0]
    assert "已压缩" in folded, folded
    note = next(m["content"] for m in a.messages if "interface checked" in str(m.get("content")))
    assert a.agent.worker.dispatch_preflight["slice_base"][:12] in note
    assert sha256(a.file.read_bytes()).hexdigest()[:12] in note
    assert "private line" not in note
    assert _turn(a, _read())[0] == first
    # The program must get the real text, even while it is visible to the model.
    query = 'r=tools.read(path="api.txt")\ninspect(r.text[:12])'
    assert "private line" in _turn(a, ("run_code", {"code": query}))[0]
    assert "未变" in _turn(a, _read())[0]


def test_new_or_removed_files_and_explicit_preconditions_after_restore(board):
    a, _ = board
    _turn(a, _read())
    worker = a.agent.worker
    snapshot = json.loads(json.dumps(worker.execution_state()))
    worker.compression.clear()
    worker.restore_execution_state(snapshot)
    current = sha256(a.file.read_bytes()).hexdigest()
    explicit = ("write", {"path": "api.txt", "content": "ignored", "expected_sha256": "0" * 64})
    assert "不匹配" in _turn(a, explicit)[0] and current == sha256(a.file.read_bytes()).hexdigest()
    a.file.unlink()
    create = ("write", {"path": "api.txt", "content": "recreated"})
    assert "不存在" in _turn(a, create)[0] and not a.file.exists()
    assert "不存在" in _turn(a, _read())[0]
    assert "已写入" in _turn(a, create)[0] and a.file.read_bytes() == b"recreated"


def test_oversized_excerpt_and_missing_scope_never_claim_the_body_is_visible(board):
    a, _ = board
    a.file.write_text("start " + "X" * 16000 + " end", encoding="utf8")
    for _ in range(2):
        view = _turn(a, _read())[0]
        assert "已裁剪" in view and "compress" in view and "未变" not in view
    assert "错误" in _turn(a, _read(path=".env"))[0]
    assert not any(e.get("reason") == "unchanged_read" for e in a.rt.log.query(type="tool_result_pruned"))
